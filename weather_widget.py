"""
weather_widget.py - polls the National Weather Service for current
conditions and the week's forecast for your location and feeds them to
the dashboard's Home page.

No API key or signup needed - the NWS API (api.weather.gov, US locations
only) is free and public. It does ask that requests carry a descriptive
User-Agent identifying the app and a contact, which is set below.

Configure your location via environment variables (see README.md):
    WEATHER_LOCATION_NAME   display label, e.g. "Austin, TX" (default: "your area")
    WEATHER_STATION_ID      NWS station ID for current conditions, e.g. "KAUS"
                             (default: "KNYC" - Central Park, NYC)
    WEATHER_LATITUDE        decimal latitude, for the forecast grid lookup
    WEATHER_LONGITUDE       decimal longitude, for the forecast grid lookup
    WEATHER_CONTACT_EMAIL   contact address NWS asks be included in the
                             User-Agent (default: a placeholder - set your own)

Find your station ID at https://www.weather.gov/ - search your city, and
the station is listed on the local forecast page.

Usage:
    import weather_widget
    threading.Thread(target=weather_widget.weather_poll_loop, args=(dashboard,), daemon=True).start()

    weather_widget.get_current_weather()   # -> {"temp_f", "description", "humidity", "wind_mph"} or None
    weather_widget.get_weekly_forecast()   # -> [{"day", "temp_f", "description"}, ...] (daytime periods) or []
"""

import os
import time

import requests

LOCATION_NAME = os.environ.get("WEATHER_LOCATION_NAME", "your area")
STATION_ID = os.environ.get("WEATHER_STATION_ID", "KNYC")  # default: Central Park, NYC
OBSERVATION_URL = f"https://api.weather.gov/stations/{STATION_ID}/observations/latest"
CONTACT_EMAIL = os.environ.get("WEATHER_CONTACT_EMAIL", "you@example.com")
HEADERS = {"User-Agent": f"(AI-Assistant-Dashboard, {CONTACT_EMAIL})"}

# Only used to resolve the forecast grid endpoint below, once, since NWS
# forecasts are served per gridpoint rather than per station. Defaults to
# NYC - override with your own coordinates.
LATITUDE = float(os.environ.get("WEATHER_LATITUDE", "40.7829"))
LONGITUDE = float(os.environ.get("WEATHER_LONGITUDE", "-73.9654"))
POINTS_URL = f"https://api.weather.gov/points/{LATITUDE},{LONGITUDE}"

# The points lookup above resolves to a stable per-location forecast URL -
# cached here after the first successful lookup so every later poll goes
# straight to the forecast endpoint instead of resolving the grid every time.
_forecast_url = None

# Station observations only refresh every ~20-60 min anyway, no need to
# hammer the API - this just controls how often we check.
POLL_SECONDS = 600


def _c_to_f(celsius):
    return celsius * 9 / 5 + 32


def _kmh_to_mph(kmh):
    return kmh * 0.621371


def get_current_weather():
    """One-shot fetch, used both by the poll loop and by the get_weather
    tool (so asking Markus for the weather gets a fresh reading, not
    whatever the dashboard last polled). Returns None on any error."""
    try:
        resp = requests.get(OBSERVATION_URL, headers=HEADERS, timeout=10)
        resp.raise_for_status()
        props = resp.json()["properties"]

        temp_c = props.get("temperature", {}).get("value")
        temp_f = round(_c_to_f(temp_c)) if temp_c is not None else None

        description = props.get("textDescription") or "Unknown"

        humidity = props.get("relativeHumidity", {}).get("value")
        humidity = round(humidity) if humidity is not None else None

        wind_kmh = props.get("windSpeed", {}).get("value")
        wind_mph = round(_kmh_to_mph(wind_kmh)) if wind_kmh is not None else None

        return {"temp_f": temp_f, "description": description,
                "humidity": humidity, "wind_mph": wind_mph}
    except Exception as e:
        print(f"Weather widget error: {e}")
        return None


def _resolve_forecast_url():
    """One-time lookup of this location's forecast grid endpoint. Cached in
    _forecast_url so later calls skip straight to the forecast fetch."""
    global _forecast_url
    if _forecast_url:
        return _forecast_url
    resp = requests.get(POINTS_URL, headers=HEADERS, timeout=10)
    resp.raise_for_status()
    _forecast_url = resp.json()["properties"]["forecast"]
    return _forecast_url


def get_weekly_forecast():
    """One-shot fetch of the week ahead. Returns a list of up to 7 dicts,
    one per daytime period, in order: {"day": "Today"/"Tuesday"/..,
    "temp_f": int, "description": str}. Returns [] on any error (no
    forecast grid resolved yet, network issue, etc.) so the dashboard can
    just show nothing instead of crashing."""
    try:
        url = _resolve_forecast_url()
        resp = requests.get(url, headers=HEADERS, timeout=10)
        resp.raise_for_status()
        periods = resp.json()["properties"]["periods"]

        days = []
        for p in periods:
            if not p.get("isDaytime"):
                continue
            days.append({
                "day": p.get("name") or "?",
                "temp_f": p.get("temperature"),
                "description": p.get("shortForecast") or "Unknown",
            })
            if len(days) == 7:
                break
        return days
    except Exception as e:
        print(f"Weather widget error (forecast): {e}")
        return []


def weather_poll_loop(dashboard):
    """Runs forever on its own thread, pushing current conditions and the
    weekly forecast to the dashboard."""
    while True:
        w = get_current_weather()
        if w:
            dashboard.set_weather(w["temp_f"], w["description"], w["humidity"], w["wind_mph"])
        forecast = get_weekly_forecast()
        if forecast:
            dashboard.set_forecast(forecast)
        time.sleep(POLL_SECONDS)
