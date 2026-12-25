"""Data update coordinator for the PV Ertragsprognose integration.

On every update cycle this coordinator:

1. Makes sure the local historical-weather cache covers the configured
   number of years (fetched once, then only extended by a day at a time).
2. Fetches the sun-hours forecast for today + the configured number of
   following days.
3. Fetches a bounded slice of historical daily generation for each PV
   system - either continuing an in-progress backfill, or refreshing the
   last couple of days once backfill is complete - and persists it to
   Home Assistant's storage so a restart doesn't require re-downloading
   years of history.
4. Fits a per-system, per-month regression model from the accumulated
   history and uses it to turn the sun-hours forecast into a kWh forecast.

All PVOutput/Open-Meteo calls are wrapped so that a transient failure of
one system or of the weather API doesn't take down the whole update - the
previous good data for that piece is kept and a warning is logged instead.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    BACKFILL_PAGES_PER_SYSTEM_PER_UPDATE,
    CONF_API_KEY,
    CONF_FORECAST_DAYS,
    CONF_HISTORY_YEARS,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_SYSTEMS,
    CONF_UPDATE_INTERVAL_MINUTES,
    DEFAULT_FORECAST_DAYS,
    DEFAULT_HISTORY_YEARS,
    DEFAULT_UPDATE_INTERVAL_MINUTES,
    DOMAIN,
    RECENT_DAYS_REFRESH,
    STORAGE_KEY_TEMPLATE,
    STORAGE_VERSION,
)
from .forecast_model import Sample, fit_month_model
from .openmeteo_client import DailyWeather, HourlyIrradiance, OpenMeteoClient, OpenMeteoError
from .pvoutput_client import PVOutputClient, PVOutputError

_LOGGER = logging.getLogger(__name__)


@dataclass
class DayPrediction:
    day: date
    kwh: float | None
    sun_hours: float | None
    sample_size: int | None
    months_used: tuple[int, ...] | None


@dataclass
class SystemForecast:
    sid: int
    name: str
    daily: list[DayPrediction] = field(default_factory=list)
    history_days_available: int = 0
    last_actual_date: date | None = None
    last_actual_kwh: float | None = None


@dataclass
class ForecastData:
    generated_at: datetime
    systems: dict[int, SystemForecast]
    total_daily: list[DayPrediction]
    # Household-total forecast (Wh) per hour, covering today + the
    # following forecast days. Used by the "next hour" sensor and by
    # energy.py for the Energy dashboard's solar-forecast graph.
    hourly_total_wh: dict[datetime, float] = field(default_factory=dict)


class PvForecastCoordinator(DataUpdateCoordinator[ForecastData]):
    """Fetches PVOutput history + Open-Meteo weather and computes a
    per-system, per-day kWh forecast.
    """

    def __init__(self, hass: HomeAssistant, entry) -> None:
        self.entry = entry
        self.systems: list[dict] = entry.data[CONF_SYSTEMS]
        self.history_years: int = entry.options.get(
            CONF_HISTORY_YEARS, entry.data.get(CONF_HISTORY_YEARS, DEFAULT_HISTORY_YEARS)
        )
        self.forecast_days: int = entry.options.get(
            CONF_FORECAST_DAYS, entry.data.get(CONF_FORECAST_DAYS, DEFAULT_FORECAST_DAYS)
        )
        latitude = entry.options.get(CONF_LATITUDE, entry.data.get(CONF_LATITUDE))
        longitude = entry.options.get(CONF_LONGITUDE, entry.data.get(CONF_LONGITUDE))
        self.latitude = latitude if latitude is not None else hass.config.latitude
        self.longitude = longitude if longitude is not None else hass.config.longitude

        session = async_get_clientsession(hass)
        self._pvoutput = PVOutputClient(session, entry.data[CONF_API_KEY])
        self._weather = OpenMeteoClient(session, self.latitude, self.longitude)

        self._store: Store = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_TEMPLATE.format(entry_id=entry.entry_id)
        )
        self._store_data: dict | None = None

        update_minutes = entry.options.get(
            CONF_UPDATE_INTERVAL_MINUTES, DEFAULT_UPDATE_INTERVAL_MINUTES
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=update_minutes),
        )

    async def _async_load_store(self) -> dict:
        if self._store_data is None:
            loaded = await self._store.async_load()
            self._store_data = loaded or {
                "weather": {},
                "generation": {},
                "generation_cursor": {},
            }
            self._store_data.setdefault("weather", {})
            self._store_data.setdefault("generation", {})
            self._store_data.setdefault("generation_cursor", {})
        return self._store_data

    async def _async_update_data(self) -> ForecastData:
        store_data = await self._async_load_store()

        today = dt_util.now().date()
        oldest_wanted = today - timedelta(days=365 * self.history_years)

        await self._async_ensure_weather_history(store_data, oldest_wanted, today - timedelta(days=1))

        try:
            forecast_weather = await self._weather.async_get_forecast(self.forecast_days)
        except OpenMeteoError as err:
            raise UpdateFailed(f"Sonnenstunden-Vorhersage nicht verfügbar: {err}") from err

        try:
            hourly_irradiance = await self._weather.async_get_hourly_forecast(self.forecast_days)
        except OpenMeteoError as err:
            _LOGGER.warning("Stündliche Strahlungsprognose nicht verfügbar: %s", err)
            hourly_irradiance = []

        for system in self.systems:
            try:
                await self._async_update_system_generation(
                    store_data, int(system["sid"]), oldest_wanted, today
                )
            except PVOutputError as err:
                _LOGGER.warning(
                    "PVOutput-Abruf für Anlage %s fehlgeschlagen, verwende bisherige Daten: %s",
                    system["sid"],
                    err,
                )

        await self._store.async_save(store_data)

        return self._compute_forecast(store_data, forecast_weather, hourly_irradiance, today)

    # -- Weather -------------------------------------------------------

    async def _async_ensure_weather_history(
        self, store_data: dict, date_from: date, date_to: date
    ) -> None:
        weather: dict[str, dict] = store_data["weather"]
        existing_dates = sorted(weather.keys())

        gaps: list[tuple[date, date]] = []
        if not existing_dates:
            gaps.append((date_from, date_to))
        else:
            earliest = date.fromisoformat(existing_dates[0])
            latest = date.fromisoformat(existing_dates[-1])
            if date_from < earliest:
                gaps.append((date_from, earliest - timedelta(days=1)))
            if latest < date_to:
                gaps.append((latest + timedelta(days=1), date_to))

        for gap_start, gap_end in gaps:
            if gap_start > gap_end:
                continue
            try:
                await self._async_fetch_weather_range(store_data, gap_start, gap_end)
            except OpenMeteoError as err:
                _LOGGER.warning(
                    "Historische Wetterdaten %s..%s nicht abrufbar: %s", gap_start, gap_end, err
                )

    async def _async_fetch_weather_range(
        self, store_data: dict, date_from: date, date_to: date
    ) -> None:
        chunk_days = 730  # ~2 years per request, comfortably small
        cursor = date_from
        while cursor <= date_to:
            chunk_end = min(date_to, cursor + timedelta(days=chunk_days - 1))
            records = await self._weather.async_get_history(cursor, chunk_end)
            for rec in records:
                store_data["weather"][rec.day.isoformat()] = _weather_to_dict(rec)
            cursor = chunk_end + timedelta(days=1)

    # -- PVOutput generation --------------------------------------------

    async def _async_update_system_generation(
        self, store_data: dict, sid: int, date_from: date, date_to: date
    ) -> None:
        """Fetch new days first, then continue the backfill if there is one."""
        generation: dict[str, int] = store_data["generation"].setdefault(str(sid), {})

        if generation:
            # Everything since the newest known day, which was probably still
            # incomplete when it was fetched. Also closes the gap after Home
            # Assistant was off, and keeps running while a backfill is going on.
            recent_from = max(
                date_from,
                min(
                    date.fromisoformat(max(generation)),
                    date_to - timedelta(days=RECENT_DAYS_REFRESH - 1),
                ),
            )
            for rec in await self._pvoutput.async_get_daily_output(
                sid, recent_from, date_to, max_pages=BACKFILL_PAGES_PER_SYSTEM_PER_UPDATE
            ):
                generation[rec.day.isoformat()] = rec.generated_wh

        cursor_map: dict[str, str] = store_data["generation_cursor"]
        oldest_str = cursor_map.get(str(sid))

        if oldest_str is None or date.fromisoformat(oldest_str) > date_from:
            backfill_to = date.fromisoformat(oldest_str) - timedelta(days=1) if oldest_str else date_to
            if backfill_to < date_from:
                cursor_map[str(sid)] = date_from.isoformat()
                return
            records = await self._pvoutput.async_get_daily_output(
                sid, date_from, backfill_to, max_pages=BACKFILL_PAGES_PER_SYSTEM_PER_UPDATE
            )
            if records:
                for rec in records:
                    generation[rec.day.isoformat()] = rec.generated_wh
                earliest_new = min(rec.day for rec in records)
                cursor_map[str(sid)] = earliest_new.isoformat()
            else:
                # Nothing returned for this whole window: treat the range
                # as exhausted so we stop re-querying it every cycle.
                cursor_map[str(sid)] = date_from.isoformat()

    # -- Model + prediction ----------------------------------------------

    def _compute_forecast(
        self,
        store_data: dict,
        forecast_weather: list[DailyWeather],
        hourly_irradiance: list[HourlyIrradiance],
        today: date,
    ) -> ForecastData:
        weather_by_date: dict[str, dict] = store_data["weather"]
        forecast_by_date = {w.day: w for w in forecast_weather}

        target_days = [today + timedelta(days=i) for i in range(self.forecast_days)]

        systems_out: dict[int, SystemForecast] = {}
        totals_by_day: dict[date, list[float]] = {d: [] for d in target_days}

        for system in self.systems:
            sid = int(system["sid"])
            name = system.get("name") or f"Anlage {sid}"
            generation: dict[str, int] = store_data["generation"].get(str(sid), {})

            samples = _build_samples(generation, weather_by_date)

            last_actual_date: date | None = None
            last_actual_kwh: float | None = None
            if generation:
                last_actual_date = date.fromisoformat(max(generation.keys()))
                last_actual_kwh = generation[last_actual_date.isoformat()] / 1000

            daily: list[DayPrediction] = []
            for day in target_days:
                weather = forecast_by_date.get(day)
                model = fit_month_model(samples, day.month) if samples else None

                if weather is None or model is None:
                    daily.append(
                        DayPrediction(
                            day=day,
                            kwh=None,
                            sun_hours=weather.sunshine_hours if weather else None,
                            sample_size=model.sample_size if model else None,
                            months_used=model.months_used if model else None,
                        )
                    )
                    continue

                kwh = round(model.predict(weather.sunshine_hours), 2)
                daily.append(
                    DayPrediction(
                        day=day,
                        kwh=kwh,
                        sun_hours=round(weather.sunshine_hours, 2),
                        sample_size=model.sample_size,
                        months_used=model.months_used,
                    )
                )
                totals_by_day[day].append(kwh)

            systems_out[sid] = SystemForecast(
                sid=sid,
                name=name,
                daily=daily,
                history_days_available=len(samples),
                last_actual_date=last_actual_date,
                last_actual_kwh=last_actual_kwh,
            )

        total_daily = [
            DayPrediction(
                day=day,
                kwh=round(sum(values), 2) if values else None,
                sun_hours=None,
                sample_size=None,
                months_used=None,
            )
            for day, values in totals_by_day.items()
        ]

        return ForecastData(
            generated_at=dt_util.now(),
            systems=systems_out,
            total_daily=total_daily,
            hourly_total_wh=_distribute_hourly(total_daily, hourly_irradiance),
        )


def _weather_to_dict(rec: DailyWeather) -> dict:
    return {
        "sun_hours": rec.sunshine_hours,
        "daylight_hours": rec.daylight_hours,
        "radiation": rec.shortwave_radiation_sum,
        "cloud": rec.cloud_cover_mean,
    }


def _distribute_hourly(
    daily_predictions: list[DayPrediction], hourly: list[HourlyIrradiance]
) -> dict[datetime, float]:
    """Shape each day's total forecast kWh into an hourly Wh curve.

    Weights each hour by its share of that day's forecast shortwave
    radiation - a coarse but dependency-free stand-in for a real intraday
    solar model, good enough to tell "more expected this hour than that
    one" apart, which is all the next-hour sensor and the Energy
    dashboard's forecast graph need.
    """
    by_day: dict[date, list[HourlyIrradiance]] = {}
    for h in hourly:
        by_day.setdefault(h.hour.date(), []).append(h)

    result: dict[datetime, float] = {}
    for prediction in daily_predictions:
        if prediction.kwh is None:
            continue
        day_hours = by_day.get(prediction.day)
        if not day_hours:
            continue
        total_radiation = sum(h.radiation for h in day_hours)
        if total_radiation <= 0:
            continue
        day_wh = prediction.kwh * 1000
        for h in day_hours:
            hour_local = h.hour.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
            result[hour_local] = day_wh * (h.radiation / total_radiation)
    return result


def _build_samples(generation: dict[str, int], weather_by_date: dict[str, dict]) -> list[Sample]:
    samples: list[Sample] = []
    for date_str, wh in generation.items():
        if not isinstance(wh, (int, float)):
            continue
        weather = weather_by_date.get(date_str)
        if weather is None:
            continue
        sun_hours = weather.get("sun_hours")
        # Days without any sunshine matter: they are what a dull winter day
        # yields, and without them the model overestimates such days.
        if sun_hours is None or sun_hours < 0:
            continue
        try:
            month = date.fromisoformat(date_str).month
        except ValueError:
            continue
        samples.append(Sample(month=month, sun_hours=sun_hours, kwh=wh / 1000))
    return samples
