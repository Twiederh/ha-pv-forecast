"""Minimal async client for the free Open-Meteo weather API.

No API key is required for non-commercial use. Two endpoints are used:

* Historical Weather (Archive) API - daily sunshine duration etc. for any
  date range back to 1940, used to build up the training data for the
  forecast model.
* Forecast API - daily sunshine duration etc. for today and the next
  couple of days, used as the input to the forecast model.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import aiohttp

from .const import (
    DAILY_WEATHER_VARIABLES,
    HOURLY_RADIATION_VARIABLE,
    OPEN_METEO_ARCHIVE_URL,
    OPEN_METEO_FORECAST_URL,
)

_LOGGER = logging.getLogger(__name__)


class OpenMeteoError(Exception):
    """Raised for any Open-Meteo API failure."""


@dataclass
class DailyWeather:
    """One day's aggregated weather data relevant to solar generation."""

    day: date
    sunshine_hours: float
    daylight_hours: float | None = None
    shortwave_radiation_sum: float | None = None
    cloud_cover_mean: float | None = None


@dataclass
class HourlyIrradiance:
    """One hour's forecast shortwave radiation (W/m^2), naive local time.

    ``hour`` is the *start* of the hour.

    Used only to shape a day's total forecast kWh into an hourly curve -
    not accurate enough on its own to derive absolute generation from.
    """

    hour: datetime
    radiation: float


class OpenMeteoClient:
    """Thin async wrapper around the Open-Meteo daily weather APIs."""

    def __init__(self, session: aiohttp.ClientSession, latitude: float, longitude: float) -> None:
        self._session = session
        self._latitude = latitude
        self._longitude = longitude

    async def async_get_history(self, date_from: date, date_to: date) -> list[DailyWeather]:
        """Fetch historical daily weather for [date_from, date_to]."""
        params = {
            "latitude": f"{self._latitude:.4f}",
            "longitude": f"{self._longitude:.4f}",
            "start_date": date_from.isoformat(),
            "end_date": date_to.isoformat(),
            "daily": ",".join(DAILY_WEATHER_VARIABLES),
            "timezone": "auto",
        }
        return await self._async_fetch(OPEN_METEO_ARCHIVE_URL, params)

    async def async_get_forecast(self, forecast_days: int) -> list[DailyWeather]:
        """Fetch forecast daily weather for the next ``forecast_days`` days
        (including today).
        """
        params = {
            "latitude": f"{self._latitude:.4f}",
            "longitude": f"{self._longitude:.4f}",
            "daily": ",".join(DAILY_WEATHER_VARIABLES),
            "forecast_days": str(forecast_days),
            "timezone": "auto",
        }
        return await self._async_fetch(OPEN_METEO_FORECAST_URL, params)

    async def async_get_hourly_forecast(self, forecast_days: int) -> list[HourlyIrradiance]:
        """Fetch hourly shortwave radiation for the next ``forecast_days``
        days (including today), used to distribute a day's forecast kWh
        across its hours.
        """
        params = {
            "latitude": f"{self._latitude:.4f}",
            "longitude": f"{self._longitude:.4f}",
            "hourly": HOURLY_RADIATION_VARIABLE,
            "forecast_days": str(forecast_days),
            "timezone": "auto",
        }
        body = await self._async_get_json(OPEN_METEO_FORECAST_URL, params)

        hourly = body.get("hourly")
        if not hourly or "time" not in hourly:
            raise OpenMeteoError(f"Unexpected Open-Meteo response: {body}")

        times = hourly["time"]
        radiation = hourly.get(HOURLY_RADIATION_VARIABLE, [None] * len(times))

        results: list[HourlyIrradiance] = []
        for i, iso_time in enumerate(times):
            if radiation[i] is None:
                continue
            # Open-Meteo reports radiation as the mean of the *preceding*
            # hour: the value labelled 13:00 covers 12:00-13:00.
            hour = datetime.fromisoformat(iso_time) - timedelta(hours=1)
            results.append(HourlyIrradiance(hour=hour, radiation=radiation[i]))
        return results

    async def _async_get_json(self, url: str, params: dict[str, str]) -> dict:
        """GET ``url``; every failure is raised as OpenMeteoError."""
        try:
            async with self._session.get(
                url, params=params, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            raise OpenMeteoError(f"{type(err).__name__}: {err}") from err
        if resp.status != 200:
            reason = body.get("reason") if isinstance(body, dict) else None
            raise OpenMeteoError(f"HTTP {resp.status}: {reason or body}")
        if not isinstance(body, dict):
            raise OpenMeteoError(f"Unexpected Open-Meteo response: {body}")
        return body

    async def _async_fetch(self, url: str, params: dict[str, str]) -> list[DailyWeather]:
        body = await self._async_get_json(url, params)

        daily = body.get("daily")
        if not daily or "time" not in daily:
            raise OpenMeteoError(f"Unexpected Open-Meteo response: {body}")

        times = daily["time"]
        sunshine = daily.get("sunshine_duration", [None] * len(times))
        daylight = daily.get("daylight_duration", [None] * len(times))
        radiation = daily.get("shortwave_radiation_sum", [None] * len(times))
        cloud = daily.get("cloud_cover_mean", [None] * len(times))

        results: list[DailyWeather] = []
        for i, iso_date in enumerate(times):
            if sunshine[i] is None:
                # No sunshine data for this day (can happen for "today" in
                # the forecast API before the model has run) - skip it.
                continue
            results.append(
                DailyWeather(
                    day=date.fromisoformat(iso_date),
                    sunshine_hours=sunshine[i] / 3600,
                    daylight_hours=(daylight[i] / 3600) if daylight[i] is not None else None,
                    shortwave_radiation_sum=radiation[i],
                    cloud_cover_mean=cloud[i],
                )
            )
        return results
