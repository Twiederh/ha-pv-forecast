"""Minimal async client for the PVOutput.org API.

Only the pieces needed by this integration are implemented:

* ``async_verify`` - a single lightweight call used by the config flow to
  check that an API key / system id combination is valid.
* ``async_get_daily_output`` - fetch daily generation totals (kWh) for a
  system over a date range, using ``getoutput.jsp``. Handles pagination,
  the free-vs-donation ``limit`` cap, and PVOutput's rate-limit headers.

PVOutput's CSV response format is not fully documented in a machine
readable way, so parsing here is deliberately defensive: for each
``;``-separated day record we only ever read field 0 (date, ``YYYYMMDD``)
and field 1 (energy generated, Wh). Any other fields (efficiency,
exported energy, peak power, ...) are ignored, and rows we can't parse are
skipped rather than raising.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import date, timedelta

import aiohttp

from .const import (
    HEADER_APIKEY,
    HEADER_RATE_LIMIT_REMAINING,
    HEADER_RATE_LIMIT_RESET,
    HEADER_SYSTEMID,
    PVOUTPUT_GETOUTPUT_URL,
    PVOUTPUT_GETSTATUS_URL,
    PVOUTPUT_MAX_BATCH_DAYS_FALLBACK,
    PVOUTPUT_MAX_BATCH_DAYS_OPTIMISTIC,
)

_LOGGER = logging.getLogger(__name__)


class PVOutputError(Exception):
    """Raised for any PVOutput API failure."""


class PVOutputAuthError(PVOutputError):
    """Raised when PVOutput rejects the API key / system id."""


@dataclass
class DailyOutput:
    """A single day's generation total for one system."""

    day: date
    generated_wh: int


class PVOutputClient:
    """Thin async wrapper around the PVOutput.org REST API."""

    def __init__(self, session: aiohttp.ClientSession, api_key: str) -> None:
        self._session = session
        self._api_key = api_key
        # Discovered lazily: some accounts (donators) can request up to 366
        # days per getoutput.jsp call, free accounts are capped at 30. We
        # start optimistic and remember the real cap once we learn it.
        self._max_batch_days = PVOUTPUT_MAX_BATCH_DAYS_OPTIMISTIC
        self._batch_days_confirmed = False
        # Simple in-memory pacing based on the rate-limit headers PVOutput
        # returns on every response (falls back to a fixed minimum gap if
        # headers are ever missing).
        self._rate_limit_remaining: int | None = None
        self._rate_limit_reset: int | None = None

    async def async_verify(self, sid: int) -> None:
        """Raise if the API key / system id combination is not valid.

        Used once by the config flow. Uses getstatus.jsp with no date,
        which is the cheapest possible authenticated call.
        """
        headers = {HEADER_APIKEY: self._api_key, HEADER_SYSTEMID: str(sid)}
        async with self._session.get(
            PVOUTPUT_GETSTATUS_URL, headers=headers, timeout=aiohttp.ClientTimeout(total=20)
        ) as resp:
            self._remember_rate_limit(resp)
            if resp.status == 401:
                raise PVOutputAuthError(await resp.text())
            if resp.status != 200:
                body = await resp.text()
                # "No status yet today" still proves that the login works.
                if resp.status != 400 or not _is_no_data(body):
                    raise PVOutputError(f"HTTP {resp.status}: {body}")

    async def async_get_daily_output(
        self, sid: int, date_from: date, date_to: date, max_pages: int | None = None
    ) -> list[DailyOutput]:
        """Fetch daily generation totals for ``sid`` in [date_from, date_to].

        Paginates backwards from ``date_to`` towards ``date_from``. Stops
        early once ``max_pages`` HTTP calls have been made (used by the
        coordinator to bound how much work happens per update cycle), or
        once PVOutput stops returning data (e.g. because the account's
        history doesn't reach that far back).
        """
        results: list[DailyOutput] = []
        window_end = date_to
        pages_fetched = 0

        while window_end >= date_from:
            if max_pages is not None and pages_fetched >= max_pages:
                break

            window_start = max(date_from, window_end - timedelta(days=self._max_batch_days - 1))
            try:
                page = await self._async_fetch_page(sid, window_start, window_end)
            except PVOutputError as err:
                if not results:
                    raise
                # Keep what this call already downloaded; the caller
                # continues from there next time.
                _LOGGER.debug("PVOutput system %s: stopping early: %s", sid, err)
                break
            pages_fetched += 1

            if page is None:
                # Batch size was rejected; _async_fetch_page already
                # lowered self._max_batch_days, retry the same window once.
                window_start = max(date_from, window_end - timedelta(days=self._max_batch_days - 1))
                page = await self._async_fetch_page(sid, window_start, window_end)
                pages_fetched += 1
                if page is None:
                    _LOGGER.warning(
                        "PVOutput system %s: giving up on window %s..%s after batch-size retry",
                        sid,
                        window_start,
                        window_end,
                    )
                    break

            if not page:
                # No data at all for this window: assume we've walked past
                # the start of this system's recorded history and stop.
                _LOGGER.debug(
                    "PVOutput system %s: no data for %s..%s, stopping backfill",
                    sid,
                    window_start,
                    window_end,
                )
                break

            results.extend(page)
            window_end = window_start - timedelta(days=1)

        return results

    async def _async_fetch_page(
        self, sid: int, date_from: date, date_to: date
    ) -> list[DailyOutput] | None:
        """Fetch one getoutput.jsp page. Returns None if the batch size
        (``limit``) was rejected and should be retried with a smaller one.
        """
        self._check_rate_limit()

        headers = {HEADER_APIKEY: self._api_key, HEADER_SYSTEMID: str(sid)}
        params = {
            "df": date_from.strftime("%Y%m%d"),
            "dt": date_to.strftime("%Y%m%d"),
            "limit": str(self._max_batch_days),
            "ascending": "0",
        }

        try:
            async with self._session.get(
                PVOUTPUT_GETOUTPUT_URL,
                headers=headers,
                params=params,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                self._remember_rate_limit(resp)
                body = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise PVOutputError(f"{type(err).__name__}: {err}") from err

        if resp.status == 401:
            raise PVOutputAuthError(body)

        if resp.status == 400 and _is_no_data(body):
            return []

        if resp.status == 400 and not self._batch_days_confirmed:
            # Most likely our optimistic 366-day limit was rejected
            # because this is a non-donating account. Back off once and
            # let the caller retry with the smaller batch size.
            _LOGGER.info(
                "PVOutput rejected limit=%s (%s), retrying with %s",
                self._max_batch_days,
                body.strip(),
                PVOUTPUT_MAX_BATCH_DAYS_FALLBACK,
            )
            self._max_batch_days = PVOUTPUT_MAX_BATCH_DAYS_FALLBACK
            self._batch_days_confirmed = True
            return None

        if resp.status == 403:
            _LOGGER.warning("PVOutput rate limit hit: %s", body.strip())
            raise PVOutputError(f"Rate limited: {body.strip()}")

        if resp.status != 200:
            raise PVOutputError(f"HTTP {resp.status}: {body.strip()}")

        self._batch_days_confirmed = True
        return _parse_getoutput_csv(body)

    def _remember_rate_limit(self, resp: aiohttp.ClientResponse) -> None:
        remaining = resp.headers.get(HEADER_RATE_LIMIT_REMAINING)
        reset = resp.headers.get(HEADER_RATE_LIMIT_RESET)
        if remaining is not None:
            try:
                self._rate_limit_remaining = int(remaining)
            except ValueError:
                pass
        if reset is not None:
            try:
                self._rate_limit_reset = int(reset)
            except ValueError:
                pass

    def _check_rate_limit(self) -> None:
        """Refuse to call PVOutput while the hourly quota is used up.

        Waiting here instead would hold up the whole update (and Home
        Assistant's startup) for minutes. The coordinator keeps its data and
        simply continues with the next update cycle.
        """
        if (
            self._rate_limit_remaining is not None
            and self._rate_limit_remaining <= 2
            and self._rate_limit_reset is not None
            and time.time() < self._rate_limit_reset
        ):
            raise PVOutputError("Hourly rate limit used up, continuing later")


def _is_no_data(body: str) -> bool:
    """Whether a 400 response only says that there is nothing to return."""
    text = body.lower()
    return any(hint in text for hint in ("no output", "no data", "no status", "not found"))


def _parse_getoutput_csv(body: str) -> list[DailyOutput]:
    """Parse a getoutput.jsp response body into DailyOutput records.

    Records are separated by ``;``, fields within a record by ``,``. Only
    field 0 (date, YYYYMMDD) and field 1 (generated Wh) are used.
    """
    results: list[DailyOutput] = []
    body = body.strip()
    if not body:
        return results

    for record in body.split(";"):
        record = record.strip()
        if not record:
            continue
        fields = record.split(",")
        if len(fields) < 2:
            continue
        raw_date, raw_generated = fields[0].strip(), fields[1].strip()
        try:
            day = date(int(raw_date[0:4]), int(raw_date[4:6]), int(raw_date[6:8]))
        except (ValueError, IndexError):
            _LOGGER.debug("Skipping unparseable date field %r", raw_date)
            continue

        if raw_generated in ("", "NaN", "-1"):
            # No data recorded for this day.
            continue
        try:
            generated_wh = int(float(raw_generated))
        except ValueError:
            _LOGGER.debug("Skipping unparseable generated field %r", raw_generated)
            continue

        results.append(DailyOutput(day=day, generated_wh=generated_wh))

    return results
