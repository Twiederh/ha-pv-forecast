"""Tests with a fake HTTP session standing in for PVOutput and Open-Meteo."""
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import aiohttp
import pytest

from custom_components.pv_forecast.coordinator import PvForecastCoordinator, _build_samples
from custom_components.pv_forecast.forecast_model import Sample, fit_month_model
from custom_components.pv_forecast.openmeteo_client import OpenMeteoClient, OpenMeteoError
from custom_components.pv_forecast.pvoutput_client import PVOutputClient, PVOutputError

SID = 24949
TODAY = date(2026, 12, 25)


class Response:
    def __init__(self, status=200, text="", json=None, headers=None):
        self.status, self._text, self._json, self.headers = status, text, json, headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return self._text

    async def json(self, content_type=None):
        return self._json


class PVOutput:
    """Knows one system's outputs, limited to 30 days per request."""

    def __init__(self, first_day, limit=30):
        self.first_day, self.limit, self.calls, self.headers = first_day, limit, [], {}
        self.error = None

    def get(self, url, headers=None, params=None, timeout=None):
        if self.error:
            raise self.error
        start, end = (datetime.strptime(params[k], "%Y%m%d").date() for k in ("df", "dt"))
        self.calls.append((start, end))
        if int(params["limit"]) > self.limit:
            return Response(400, "Bad request 400: Invalid limit")
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        days = [d for d in days if d >= self.first_day]
        if not days:
            return Response(400, "Bad request 400: No outputs found")
        return Response(text=";".join(f"{d:%Y%m%d},5000,1" for d in days), headers=self.headers)


def _update(session, store, today=TODAY, years=1):
    fake = SimpleNamespace(_pvoutput=PVOutputClient(session, "key"))
    return PvForecastCoordinator._async_update_system_generation(
        fake, store, SID, today - timedelta(days=365 * years), today
    )


def _store():
    return {"generation": {}, "generation_cursor": {}}


async def test_backfill_ends_where_the_system_starts():
    session, store = PVOutput(TODAY - timedelta(days=100)), _store()
    for _ in range(5):
        await _update(session, store)
    days = store["generation"][str(SID)]
    assert len(days) == 101
    assert store["generation_cursor"][str(SID)] == (TODAY - timedelta(days=365)).isoformat()
    session.calls.clear()
    await _update(session, store)
    assert session.calls[-1] == (TODAY - timedelta(days=1), TODAY)


async def test_gap_after_downtime_is_closed():
    session, store = PVOutput(date(2020, 1, 1), limit=366), _store()
    await _update(session, store)
    later = TODAY + timedelta(days=9)
    await _update(session, store, today=later)
    days = store["generation"][str(SID)]
    assert all((TODAY + timedelta(days=i)).isoformat() in days for i in range(10))


async def test_new_days_are_fetched_during_backfill():
    session, store = PVOutput(date(2020, 1, 1)), _store()
    await _update(session, store, years=4)
    await _update(session, store, today=TODAY + timedelta(days=1), years=4)
    assert (TODAY + timedelta(days=1)).isoformat() in store["generation"][str(SID)]


@pytest.mark.parametrize("error", [aiohttp.ClientError("down"), TimeoutError()])
async def test_network_errors_use_the_clients_own_exceptions(error):
    session = PVOutput(TODAY)
    session.error = error
    with pytest.raises(PVOutputError):
        await _update(session, _store())
    with pytest.raises(OpenMeteoError):
        await OpenMeteoClient(session, 51, 9).async_get_forecast(3)


async def test_used_up_rate_limit_keeps_data_and_does_not_wait():
    session, store = PVOutput(date(2020, 1, 1)), _store()
    session.headers = {
        "X-Rate-Limit-Remaining": "1",
        "X-Rate-Limit-Reset": str(int(time.time()) + 3000),
    }
    await _update(session, store)
    assert len(store["generation"][str(SID)]) == 30


async def test_hourly_radiation_is_attributed_to_the_hour_it_covers():
    body = {"hourly": {"time": ["2026-06-01T13:00"], "shortwave_radiation": [800.0]}}
    session = SimpleNamespace(get=lambda *a, **k: Response(json=body))
    [hour] = await OpenMeteoClient(session, 51, 9).async_get_hourly_forecast(1)
    assert hour.hour == datetime(2026, 6, 1, 12)


def test_sunless_days_are_part_of_the_model():
    generation = {f"2025-12-{d:02d}": 1000 for d in range(1, 11)}
    weather = {day: {"sun_hours": 0.0} for day in generation}
    samples = _build_samples(generation, weather)
    assert len(samples) == 10
    assert fit_month_model(samples, 12).predict(0.0) == pytest.approx(1.0)
    samples += [Sample(12, 5.0, 11.0) for _ in range(10)]
    model = fit_month_model(samples, 12)
    assert model.predict(0.0) == pytest.approx(1.0)
    assert model.predict(5.0) == pytest.approx(11.0)
