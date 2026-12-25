"""Config flow for PV Ertragsprognose."""
from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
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
    MAX_FORECAST_DAYS,
    MAX_HISTORY_YEARS,
    MIN_FORECAST_DAYS,
    MIN_HISTORY_YEARS,
)
from .pvoutput_client import PVOutputAuthError, PVOutputClient, PVOutputError

_LOGGER = logging.getLogger(__name__)


def _systems_schema(defaults: dict | None = None) -> vol.Schema:
    defaults = defaults or {}
    return vol.Schema(
        {
            vol.Required(CONF_API_KEY, default=defaults.get(CONF_API_KEY, "")): str,
            vol.Required("system_1_sid", default=defaults.get("system_1_sid", "")): str,
            vol.Required("system_1_name", default=defaults.get("system_1_name", "")): str,
            vol.Optional("system_2_sid", default=defaults.get("system_2_sid", "")): str,
            vol.Optional("system_2_name", default=defaults.get("system_2_name", "")): str,
            vol.Optional("system_3_sid", default=defaults.get("system_3_sid", "")): str,
            vol.Optional("system_3_name", default=defaults.get("system_3_name", "")): str,
            vol.Optional(
                CONF_HISTORY_YEARS, default=defaults.get(CONF_HISTORY_YEARS, DEFAULT_HISTORY_YEARS)
            ): vol.All(vol.Coerce(int), vol.Range(min=MIN_HISTORY_YEARS, max=MAX_HISTORY_YEARS)),
            vol.Optional(
                CONF_FORECAST_DAYS,
                default=defaults.get(CONF_FORECAST_DAYS, DEFAULT_FORECAST_DAYS),
            ): vol.All(vol.Coerce(int), vol.Range(min=MIN_FORECAST_DAYS, max=MAX_FORECAST_DAYS)),
        }
    )


def _parse_systems(user_input: dict[str, Any]) -> list[dict]:
    systems = []
    for i in (1, 2, 3):
        raw_sid = str(user_input.get(f"system_{i}_sid", "")).strip()
        if not raw_sid:
            continue
        name = str(user_input.get(f"system_{i}_name", "")).strip() or f"Anlage {raw_sid}"
        systems.append({"sid": int(raw_sid), "name": name})
    return systems


class PvForecastConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for PV Ertragsprognose."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                systems = _parse_systems(user_input)
            except ValueError:
                errors["base"] = "invalid_system_id"
                systems = []

            if not systems:
                errors["base"] = "no_systems"

            if not errors:
                session = async_get_clientsession(self.hass)
                client = PVOutputClient(session, user_input[CONF_API_KEY])
                try:
                    await client.async_verify(systems[0]["sid"])
                except PVOutputAuthError:
                    errors["base"] = "invalid_auth"
                except (PVOutputError, aiohttp.ClientError, TimeoutError):
                    errors["base"] = "cannot_connect"

            if not errors:
                unique_id = "_".join(str(s["sid"]) for s in systems)
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()

                data = {
                    CONF_API_KEY: user_input[CONF_API_KEY],
                    CONF_SYSTEMS: systems,
                    CONF_HISTORY_YEARS: user_input[CONF_HISTORY_YEARS],
                    CONF_FORECAST_DAYS: user_input[CONF_FORECAST_DAYS],
                }
                title = "PV Ertragsprognose (" + ", ".join(s["name"] for s in systems) + ")"
                return self.async_create_entry(title=title, data=data)

        return self.async_show_form(
            step_id="user", data_schema=_systems_schema(user_input), errors=errors
        )

    @staticmethod
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return PvForecastOptionsFlow(config_entry)


class PvForecastOptionsFlow(config_entries.OptionsFlow):
    """Options: forecast horizon, history depth, update interval, and an
    optional manual latitude/longitude override (defaults to the Home
    Assistant instance's own location).
    """

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current = self._config_entry.options
        data = self._config_entry.data
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_HISTORY_YEARS,
                    default=current.get(CONF_HISTORY_YEARS, data.get(CONF_HISTORY_YEARS, DEFAULT_HISTORY_YEARS)),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_HISTORY_YEARS, max=MAX_HISTORY_YEARS)),
                vol.Optional(
                    CONF_FORECAST_DAYS,
                    default=current.get(CONF_FORECAST_DAYS, data.get(CONF_FORECAST_DAYS, DEFAULT_FORECAST_DAYS)),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_FORECAST_DAYS, max=MAX_FORECAST_DAYS)),
                vol.Optional(
                    CONF_UPDATE_INTERVAL_MINUTES,
                    default=current.get(CONF_UPDATE_INTERVAL_MINUTES, DEFAULT_UPDATE_INTERVAL_MINUTES),
                ): vol.All(vol.Coerce(int), vol.Range(min=5, max=360)),
                vol.Optional(
                    CONF_LATITUDE, default=current.get(CONF_LATITUDE, self.hass.config.latitude)
                ): vol.Coerce(float),
                vol.Optional(
                    CONF_LONGITUDE, default=current.get(CONF_LONGITUDE, self.hass.config.longitude)
                ): vol.Coerce(float),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
