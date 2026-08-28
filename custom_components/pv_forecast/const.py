"""Constants for the PV Ertragsprognose (PV Forecast) integration."""
from __future__ import annotations

from datetime import timedelta

DOMAIN = "pv_forecast"

PLATFORMS = ["sensor"]

# --- Config / options keys -------------------------------------------------
CONF_API_KEY = "api_key"
CONF_SYSTEMS = "systems"  # list[dict]: {"sid": int, "name": str}
CONF_SYSTEM_SID = "sid"
CONF_SYSTEM_NAME = "name"
CONF_HISTORY_YEARS = "history_years"
CONF_FORECAST_DAYS = "forecast_days"
CONF_UPDATE_INTERVAL_MINUTES = "update_interval_minutes"
CONF_LATITUDE = "latitude"
CONF_LONGITUDE = "longitude"

DEFAULT_HISTORY_YEARS = 4
DEFAULT_FORECAST_DAYS = 3
DEFAULT_UPDATE_INTERVAL_MINUTES = 30
DEFAULT_UPDATE_INTERVAL = timedelta(minutes=DEFAULT_UPDATE_INTERVAL_MINUTES)

MIN_FORECAST_DAYS = 1
MAX_FORECAST_DAYS = 3
MIN_HISTORY_YEARS = 1
MAX_HISTORY_YEARS = 10

MAX_SYSTEMS = 6

# --- PVOutput API ------------------------------------------------------------
PVOUTPUT_BASE_URL = "https://pvoutput.org/service/r2"
PVOUTPUT_GETSTATUS_URL = f"{PVOUTPUT_BASE_URL}/getstatus.jsp"
PVOUTPUT_GETOUTPUT_URL = f"{PVOUTPUT_BASE_URL}/getoutput.jsp"

HEADER_APIKEY = "X-Pvoutput-Apikey"
HEADER_SYSTEMID = "X-Pvoutput-SystemId"

HEADER_RATE_LIMIT_REMAINING = "X-Rate-Limit-Remaining"
HEADER_RATE_LIMIT_LIMIT = "X-Rate-Limit-Limit"
HEADER_RATE_LIMIT_RESET = "X-Rate-Limit-Reset"

# Conservative fallback if the API doesn't report rate-limit headers.
FALLBACK_MAX_CALLS_PER_HOUR = 55

# Free (non-donating) PVOutput accounts are capped at 30 results per
# getoutput.jsp request; donating accounts can request up to 366. We start
# optimistic and back off automatically if the API rejects the larger value.
PVOUTPUT_MAX_BATCH_DAYS_OPTIMISTIC = 366
PVOUTPUT_MAX_BATCH_DAYS_FALLBACK = 30

# How many getoutput.jsp pages (one page = one HTTP call) to fetch per
# system on each coordinator update while historical backfill is still in
# progress. Kept low so three systems together stay far below the hourly
# rate limit even at a 30 minute update interval.
BACKFILL_PAGES_PER_SYSTEM_PER_UPDATE = 2

# Number of most-recent days to re-fetch on every update once backfill is
# complete, so provisional/incomplete "today" values get corrected once
# PVOutput finalises them.
RECENT_DAYS_REFRESH = 2

# --- Open-Meteo API ----------------------------------------------------------
OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

DAILY_WEATHER_VARIABLES = [
    "sunshine_duration",
    "daylight_duration",
    "shortwave_radiation_sum",
    "cloud_cover_mean",
]

# Used to shape the total daily forecast into an hourly curve (for the
# "next hour" sensor and the Energy dashboard's solar-forecast graph).
HOURLY_RADIATION_VARIABLE = "shortwave_radiation"

# --- Model -------------------------------------------------------------------
# Minimum number of (sun_hours, kWh) samples required in a calendar-month
# bucket before we trust a month-specific regression. Below this we widen
# the bucket to include neighbouring months.
MIN_SAMPLES_PER_BUCKET = 10

# --- Storage -----------------------------------------------------------------
STORAGE_VERSION = 1
STORAGE_KEY_TEMPLATE = f"{DOMAIN}_{{entry_id}}_history"

ATTR_SUN_HOURS_FORECAST = "sun_hours_forecast"
ATTR_MODEL_SAMPLE_SIZE = "model_sample_size"
ATTR_MODEL_MONTH_BUCKET = "model_month_bucket"
ATTR_HISTORY_DAYS_AVAILABLE = "history_days_available"
ATTR_LAST_ACTUAL_DATE = "last_actual_generation_date"
ATTR_LAST_ACTUAL_KWH = "last_actual_generation_kwh"
