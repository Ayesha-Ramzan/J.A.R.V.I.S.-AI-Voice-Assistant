"""
JARVIS WEATHER.

Works with no configuration at all: Open-Meteo needs no API key, and the
location comes from the machine's IP address. Both can be overridden —
set WEATHER_LATITUDE / WEATHER_LONGITUDE / WEATHER_CITY in backend/.env to
pin a location, or OPENWEATHER_API_KEY to use OpenWeatherMap instead.

Replies are written to be spoken, so they are plain sentences with rounded
numbers rather than a table of readings.
"""

import datetime
import os
from typing import Any, Dict, Optional, Tuple

import requests
from dotenv import load_dotenv

import platform_utils as pu

load_dotenv()

OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "").strip()
CONFIGURED_LAT = os.getenv("WEATHER_LATITUDE", "").strip()
CONFIGURED_LON = os.getenv("WEATHER_LONGITUDE", "").strip()
CONFIGURED_CITY = os.getenv("WEATHER_CITY", "").strip()

# WMO weather interpretation codes, which is what Open-Meteo returns.
# Phrased as they would be spoken, not as the standard's terse labels.
WMO_CODES = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "foggy with freezing fog",
    51: "drizzling lightly",
    53: "drizzling",
    55: "drizzling heavily",
    56: "freezing drizzle",
    57: "heavy freezing drizzle",
    61: "raining lightly",
    63: "raining",
    65: "raining heavily",
    66: "freezing rain",
    67: "heavy freezing rain",
    71: "snowing lightly",
    73: "snowing",
    75: "snowing heavily",
    77: "snow grains",
    80: "with light rain showers",
    81: "with rain showers",
    82: "with violent rain showers",
    85: "with light snow showers",
    86: "with heavy snow showers",
    95: "thunderstorms",
    96: "thunderstorms with hail",
    99: "thunderstorms with heavy hail",
}

# Cached so repeated "what's the weather" questions in one session do not
# re-geolocate. The location of a desktop rarely changes mid-conversation.
_location_cache: Optional[Dict[str, Any]] = None

# Free IP-geolocation services, tried in order. Several are listed because
# these come and go: rate limits, Cloudflare challenges and outages are all
# common, and one of them being unreachable should not cost you the feature.
# Each entry names the URL and the JSON keys holding latitude/longitude/city.
_IP_GEOCODERS = [
    {"url": "http://ip-api.com/json/", "lat": "lat", "lon": "lon", "city": "city"},
    {"url": "https://ipwho.is/", "lat": "latitude", "lon": "longitude", "city": "city"},
    {"url": "https://ipapi.co/json/", "lat": "latitude", "lon": "longitude", "city": "city"},
]


def _try_ip_geocoder(provider: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """Ask one provider where this machine is. None means "try the next one"."""
    try:
        res = requests.get(provider["url"], timeout=6, headers={"User-Agent": "JARVIS/2.0"})
        if res.status_code != 200:
            return None

        data = res.json()
        # ipwho.is reports failure in the body with a 200 status.
        if data.get("success") is False:
            return None

        lat, lon = data.get(provider["lat"]), data.get(provider["lon"])
        if lat is None or lon is None:
            return None

        return {
            "status": "success",
            "latitude": float(lat),
            "longitude": float(lon),
            "city": data.get(provider["city"]) or data.get("region") or "your location",
        }
    except Exception as e:
        print(f"IP geolocation via {provider['url']} failed: {e}")
        return None


def _describe_code(code: int) -> str:
    return WMO_CODES.get(code, "unsettled")


def _resolve_location() -> Dict[str, Any]:
    """
    Work out where "here" is.

    Precedence: an explicitly configured lat/long, then a configured city name,
    then IP geolocation. The IP lookup is the only one that needs the network,
    and it is cached for the life of the process.
    """
    global _location_cache

    if CONFIGURED_LAT and CONFIGURED_LON:
        try:
            return {
                "status": "success",
                "latitude": float(CONFIGURED_LAT),
                "longitude": float(CONFIGURED_LON),
                "city": CONFIGURED_CITY or "your saved location",
            }
        except ValueError:
            pass  # bad config falls through to the lookups below

    if CONFIGURED_CITY:
        geocoded = geocode_city(CONFIGURED_CITY)
        if geocoded.get("status") == "success":
            return geocoded

    if _location_cache:
        return _location_cache

    for provider in _IP_GEOCODERS:
        located = _try_ip_geocoder(provider)
        if located:
            _location_cache = located
            return located

    return {
        "status": "error",
        "message": (
            "I could not work out where you are. Set WEATHER_CITY in backend/.env "
            "and I will use that instead."
        ),
    }


def geocode_city(city: str) -> Dict[str, Any]:
    """Turn a spoken city name into coordinates via Open-Meteo's geocoder."""
    city = (city or "").strip()
    if not city:
        return {"status": "error", "message": "Tell me which city you want the weather for."}

    try:
        res = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "en", "format": "json"},
            timeout=8,
        )
        res.raise_for_status()
        results = res.json().get("results") or []
        if not results:
            return {"status": "error", "message": f"I could not find a place called {city}."}

        hit = results[0]
        # Include the country so "Hyderabad" is unambiguous when spoken back.
        label = hit.get("name", city)
        country = hit.get("country")
        return {
            "status": "success",
            "latitude": hit["latitude"],
            "longitude": hit["longitude"],
            "city": f"{label}, {country}" if country else label,
        }
    except Exception as e:
        return {"status": "error", "message": f"Could not look up that city: {e}"}


def _fetch_open_meteo(lat: float, lon: float, days: int = 1) -> Dict[str, Any]:
    res = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                       "wind_speed_10m,weather_code,is_day",
            "daily": "temperature_2m_max,temperature_2m_min,weather_code,"
                     "precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": max(1, min(days, 7)),
        },
        timeout=12,
    )
    res.raise_for_status()
    return res.json()


def _fetch_openweather(lat: float, lon: float) -> Dict[str, Any]:
    res = requests.get(
        "https://api.openweathermap.org/data/2.5/weather",
        params={"lat": lat, "lon": lon, "appid": OPENWEATHER_API_KEY, "units": "metric"},
        timeout=10,
    )
    res.raise_for_status()
    return res.json()


def get_weather(city: str = "") -> Dict[str, Any]:
    """
    Current conditions for a named city, or for wherever this machine is.

    Returns the standard result shape; `message` is a spoken-English sentence
    and the numeric fields are there for the UI to render separately.
    """
    if not pu.is_online():
        return pu.offline_message("check the weather")

    location = geocode_city(city) if (city or "").strip() else _resolve_location()
    if location.get("status") != "success":
        return location

    lat, lon = location["latitude"], location["longitude"]
    place = location["city"]

    try:
        if OPENWEATHER_API_KEY:
            data = _fetch_openweather(lat, lon)
            temp = round(data["main"]["temp"])
            feels = round(data["main"]["feels_like"])
            humidity = data["main"]["humidity"]
            wind = round(data["wind"]["speed"] * 3.6)  # m/s reported, km/h spoken
            condition = data["weather"][0]["description"]
            high = round(data["main"].get("temp_max", temp))
            low = round(data["main"].get("temp_min", temp))
        else:
            data = _fetch_open_meteo(lat, lon)
            current = data["current"]
            daily = data.get("daily", {})
            temp = round(current["temperature_2m"])
            feels = round(current["apparent_temperature"])
            humidity = round(current["relative_humidity_2m"])
            wind = round(current["wind_speed_10m"])
            condition = _describe_code(int(current["weather_code"]))
            high = round((daily.get("temperature_2m_max") or [temp])[0])
            low = round((daily.get("temperature_2m_min") or [temp])[0])
    except requests.RequestException as e:
        return {
            "status": "error",
            "message": f"I could not reach the weather service: {e}",
        }
    except (KeyError, IndexError, TypeError) as e:
        return {
            "status": "error",
            "message": f"The weather service returned something I could not read: {e}",
        }

    # Only mention "feels like" when it differs enough to be worth saying.
    feels_clause = f", though it feels like {feels}" if abs(feels - temp) >= 2 else ""
    sentence = (
        f"It is {temp} degrees in {place} and {condition}{feels_clause}. "
        f"Humidity is {humidity} percent with wind at {wind} kilometres per hour. "
        f"Today's high is {high} and the low is {low}."
    )

    return {
        "status": "success",
        "city": place,
        "temperature": temp,
        "feels_like": feels,
        "humidity": humidity,
        "wind_kph": wind,
        "condition": condition,
        "high": high,
        "low": low,
        "message": sentence,
    }


# ============================================================================
# FORECAST
#
# Open-Meteo only, deliberately: the free OpenWeather tier does not include a
# daily forecast endpoint, so falling back to it here would fail for anyone
# who set a key expecting it to help.
# ============================================================================
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _day_name(iso_date: str, index: int) -> str:
    """Turn a forecast date into how a person would say it."""
    if index == 0:
        return "Today"
    if index == 1:
        return "Tomorrow"
    try:
        parts = [int(p) for p in iso_date.split("-")]
        return _WEEKDAYS[datetime.date(*parts).weekday()]
    except Exception:
        return f"Day {index + 1}"


def get_forecast(city: str = "", days: int = 3) -> Dict[str, Any]:
    """
    Multi-day forecast for a named city, or wherever this machine is.

    Spoken as a few short sentences rather than a table, because it is read
    aloud — a listener cannot scan columns.
    """
    if not pu.is_online():
        return pu.offline_message("check the forecast")

    days = max(1, min(int(days or 3), 7))

    location = geocode_city(city) if (city or "").strip() else _resolve_location()
    if location.get("status") != "success":
        return location

    try:
        data = _fetch_open_meteo(location["latitude"], location["longitude"], days=days)
        daily = data.get("daily") or {}
        dates = daily.get("time") or []
        highs = daily.get("temperature_2m_max") or []
        lows = daily.get("temperature_2m_min") or []
        codes = daily.get("weather_code") or []
        rain = daily.get("precipitation_probability_max") or []
    except requests.RequestException as e:
        return {"status": "error", "message": f"I could not reach the weather service: {e}"}
    except (KeyError, TypeError) as e:
        return {"status": "error", "message": f"The forecast came back unreadable: {e}"}

    if not dates:
        return {"status": "error", "message": "No forecast is available for that location."}

    entries = []
    sentences = []
    for index in range(min(days, len(dates))):
        label = _day_name(dates[index], index)
        high = round(highs[index]) if index < len(highs) else None
        low = round(lows[index]) if index < len(lows) else None
        condition = _describe_code(int(codes[index])) if index < len(codes) else "unsettled"
        chance = round(rain[index]) if index < len(rain) and rain[index] is not None else None

        entries.append({
            "date": dates[index],
            "label": label,
            "high": high,
            "low": low,
            "condition": condition,
            "rain_chance": chance,
        })

        sentence = f"{label}: {condition}, high {high} and low {low}"
        # Only mention rain when it is actually likely — a 5% chance every day
        # is noise in a spoken forecast.
        if chance is not None and chance >= 30:
            sentence += f", with a {chance} percent chance of rain"
        sentences.append(sentence + ".")

    place = location["city"]
    message = f"Forecast for {place}. " + " ".join(sentences)

    return {
        "status": "success",
        "city": place,
        "days": len(entries),
        "forecast": entries,
        "message": message,
    }
