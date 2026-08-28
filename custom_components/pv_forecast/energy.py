"""Energy dashboard integration.

Implements the ``async_get_solar_forecast`` hook Home Assistant's Energy
dashboard looks for on any domain listed in an energy source's
``config_entry_solar_forecast``. Returns the household-total hourly
forecast (summed across all configured PVOutput systems) so this
integration's single config entry can be used there in place of
forecast.solar's one-entry-per-system setup.
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import PvForecastCoordinator


async def async_get_solar_forecast(
    hass: HomeAssistant, config_entry_id: str
) -> dict[str, dict[str, float]] | None:
    coordinator: PvForecastCoordinator | None = hass.data.get(DOMAIN, {}).get(config_entry_id)
    if coordinator is None or coordinator.data is None:
        return None

    return {
        "wh_hours": {
            hour.isoformat(): round(wh, 1)
            for hour, wh in coordinator.data.hourly_total_wh.items()
        }
    }
