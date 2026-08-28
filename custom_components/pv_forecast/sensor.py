"""Sensor platform for PV Ertragsprognose.

Creates, per configured PV system, one sensor per forecast day (today,
tomorrow, ...) plus two diagnostic sensors (last known actual generation,
and how many historical data points the model is currently based on), and
additionally a set of "total" forecast-day sensors summed across all
configured systems.
"""
from __future__ import annotations

from datetime import timedelta

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_LAST_ACTUAL_DATE,
    ATTR_MODEL_MONTH_BUCKET,
    ATTR_MODEL_SAMPLE_SIZE,
    ATTR_SUN_HOURS_FORECAST,
    DOMAIN,
)
from .coordinator import PvForecastCoordinator

DAY_TRANSLATION_KEYS = ["day_0", "day_1", "day_2", "day_3", "day_4"]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: PvForecastCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[SensorEntity] = []

    for system in coordinator.systems:
        sid = int(system["sid"])
        name = system.get("name") or f"Anlage {sid}"
        for offset in range(coordinator.forecast_days):
            entities.append(PvForecastDaySensor(coordinator, entry, sid, name, offset))
        entities.append(PvForecastLastActualSensor(coordinator, entry, sid, name))
        entities.append(PvForecastHistorySensor(coordinator, entry, sid, name))

    for offset in range(coordinator.forecast_days):
        entities.append(PvForecastDaySensor(coordinator, entry, None, "Gesamt", offset))
    entities.append(PvForecastNextHourSensor(coordinator, entry, "Gesamt"))

    async_add_entities(entities)


class _BaseForecastEntity(CoordinatorEntity[PvForecastCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "kWh"
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:solar-power-variant"

    def __init__(
        self, coordinator: PvForecastCoordinator, entry: ConfigEntry, sid: int | None, name: str
    ) -> None:
        super().__init__(coordinator)
        self._sid = sid
        self._entry = entry

        if sid is None:
            device_identifier = f"{entry.entry_id}_total"
            model = "Summe aller Anlagen"
        else:
            device_identifier = f"{entry.entry_id}_{sid}"
            model = f"PVOutput-System {sid}"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_identifier)},
            name=name,
            manufacturer="PV Ertragsprognose",
            model=model,
        )

    def _system_forecast(self):
        if self._sid is None:
            return None
        return self.coordinator.data.systems.get(self._sid)


class PvForecastDaySensor(_BaseForecastEntity):
    """Forecast kWh for one specific day (today / tomorrow / ...)."""

    def __init__(
        self,
        coordinator: PvForecastCoordinator,
        entry: ConfigEntry,
        sid: int | None,
        name: str,
        day_offset: int,
    ) -> None:
        super().__init__(coordinator, entry, sid, name)
        self._day_offset = day_offset
        translation_key = DAY_TRANSLATION_KEYS[day_offset] if day_offset < len(
            DAY_TRANSLATION_KEYS
        ) else f"day_{day_offset}"
        self._attr_translation_key = translation_key
        suffix = sid if sid is not None else "total"
        self._attr_unique_id = f"{entry.entry_id}_{suffix}_day{day_offset}"

    @property
    def _day_prediction(self):
        data = self.coordinator.data
        if data is None:
            return None
        if self._sid is None:
            series = data.total_daily
        else:
            system = data.systems.get(self._sid)
            series = system.daily if system else None
        if not series or self._day_offset >= len(series):
            return None
        return series[self._day_offset]

    @property
    def native_value(self):
        prediction = self._day_prediction
        return prediction.kwh if prediction else None

    @property
    def extra_state_attributes(self):
        prediction = self._day_prediction
        if prediction is None:
            return {}
        attrs = {"date": prediction.day.isoformat()}
        if prediction.sun_hours is not None:
            attrs[ATTR_SUN_HOURS_FORECAST] = prediction.sun_hours
        if prediction.sample_size is not None:
            attrs[ATTR_MODEL_SAMPLE_SIZE] = prediction.sample_size
        if prediction.months_used is not None:
            attrs[ATTR_MODEL_MONTH_BUCKET] = list(prediction.months_used)
        return attrs


class PvForecastNextHourSensor(_BaseForecastEntity):
    """Forecast kWh for the next full clock hour, summed across all
    configured systems. Derived from the total daily forecast, shaped by
    the forecast irradiance curve for that day (see
    ``coordinator._distribute_hourly``) - a coarse intraday split, not an
    independently modelled hourly forecast.
    """

    _attr_translation_key = "next_hour"
    _attr_suggested_display_precision = 3

    def __init__(self, coordinator: PvForecastCoordinator, entry: ConfigEntry, name: str) -> None:
        super().__init__(coordinator, entry, None, name)
        self._attr_unique_id = f"{entry.entry_id}_total_next_hour"

    @property
    def _next_hour_start(self):
        return dt_util.now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    @property
    def native_value(self):
        data = self.coordinator.data
        if data is None or not data.hourly_total_wh:
            return None
        wh = data.hourly_total_wh.get(self._next_hour_start)
        return round(wh / 1000, 3) if wh is not None else None

    @property
    def extra_state_attributes(self):
        return {"hour_start": self._next_hour_start.isoformat()}


class PvForecastLastActualSensor(_BaseForecastEntity):
    """Diagnostic: most recent day PVOutput has confirmed generation for."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "last_actual"

    def __init__(
        self, coordinator: PvForecastCoordinator, entry: ConfigEntry, sid: int, name: str
    ) -> None:
        super().__init__(coordinator, entry, sid, name)
        self._attr_unique_id = f"{entry.entry_id}_{sid}_last_actual"

    @property
    def native_value(self):
        system = self._system_forecast()
        return system.last_actual_kwh if system else None

    @property
    def extra_state_attributes(self):
        system = self._system_forecast()
        if not system or not system.last_actual_date:
            return {}
        return {ATTR_LAST_ACTUAL_DATE: system.last_actual_date.isoformat()}


class PvForecastHistorySensor(_BaseForecastEntity):
    """Diagnostic: how many historical (sun hours, kWh) samples the model
    for this system currently has available.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "history_days_available"
    _attr_native_unit_of_measurement = "d"
    _attr_icon = "mdi:database-clock"

    def __init__(
        self, coordinator: PvForecastCoordinator, entry: ConfigEntry, sid: int, name: str
    ) -> None:
        super().__init__(coordinator, entry, sid, name)
        self._attr_unique_id = f"{entry.entry_id}_{sid}_history_days"

    @property
    def native_value(self):
        system = self._system_forecast()
        return system.history_days_available if system else None
