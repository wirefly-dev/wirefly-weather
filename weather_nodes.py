"""Weather: the forecast for a place, and what solar panels should produce there, from Open-Meteo (no key)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any, ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from wirefly.node import Field, Msg, Node, SendFn
from wirefly.nodes.dashboard import page_field

URL = "https://api.open-meteo.com/v1/forecast"
HEADERS = {"User-Agent": "github.com/wirefly-dev/wirefly-weather", "Accept": "application/json"}
KEEP = 600.0  # seconds an answer is used again: the free service blocks an address that insists
NO_PLACE = "give the latitude and the longitude"

SKY = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "freezing fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "light freezing drizzle",
    57: "freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light showers",
    81: "showers",
    82: "violent showers",
    85: "light snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with light hail",
    97: "heavy thunderstorm",
    99: "thunderstorm with heavy hail",
}


class WeatherError(RuntimeError):
    pass


def now() -> datetime:
    return datetime.now(UTC)


def degrees(text: str, limit: int, what: str) -> float:
    if not text.strip():
        raise WeatherError(NO_PLACE)
    try:
        value = float(text.strip().replace(",", "."))
    except ValueError:
        raise WeatherError(f"the {what} is not a number") from None
    if not -limit <= value <= limit:  # also refuses nan
        raise WeatherError(f"the {what} must be between -{limit} and {limit}")
    return round(value, 2)  # about 1 km: enough for a forecast, and it does not tell the service which house


def place_field(title: str, example: str) -> Any:
    return Field(default="", title=title, max_length=60, hint=f"e.g. {example}, or ${{{title.upper()}}}")


class WeatherNode(Node):
    category: ClassVar[str] = "weather"
    outputs = 1
    output_labels: ClassVar[list[str]] = ["forecast"]
    transport: ClassVar[Any] = None  # tests: an httpx transport instead of the network

    def place(self) -> dict[str, float]:
        return {
            "latitude": degrees(self.config.latitude, 90, "latitude"),
            "longitude": degrees(self.config.longitude, 180, "longitude"),
        }

    async def on_start(self) -> None:
        self._kept: tuple[float, dict[str, Any]] | None = None
        try:
            self.place()
        except WeatherError as exc:
            self.status("red", str(exc))

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        try:
            answer = await self.ask()
            try:
                out = self.read(answer)
            except (ValueError, KeyError, TypeError, IndexError):
                self._kept = None
                raise WeatherError("Open-Meteo's answer is not the expected one") from None
        except WeatherError as exc:
            self.status("red", str(exc))
            raise
        await send({**msg, **out})

    async def ask(self) -> dict[str, Any]:
        params = {**self.place(), "timezone": "auto", **self.query()}
        if self._kept and time.monotonic() - self._kept[0] < KEEP:
            return self._kept[1]
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=20, headers=HEADERS) as http:
                r = await http.get(URL, params=params)
            answer = r.json()
        except httpx.HTTPError as exc:
            raise WeatherError(f"Open-Meteo does not answer ({type(exc).__name__})") from None
        except ValueError:
            raise WeatherError(f"Open-Meteo's answer is not the expected one (HTTP {r.status_code})") from None
        if r.status_code != 200:
            reason = answer.get("reason") if isinstance(answer, dict) else None
            raise WeatherError(f"Open-Meteo refuses: {str(reason or f'HTTP {r.status_code}')[:200]}")
        self._kept = (time.monotonic(), answer)
        return answer

    def query(self) -> dict[str, Any]:
        raise NotImplementedError

    def read(self, answer: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


class WeatherForecast(WeatherNode):
    """The weather now, hour by hour for 24 hours, and for the next days.

    From [Open-Meteo](https://open-meteo.com), without an account or a key: to skip the watering when rain is
    coming, close the awning before the wind, or show the week on the dashboard.

    ### Inputs
    - Any message asks for the forecast.

    ### Outputs
    - **Forecast** — `payload` has:
      - `now`: `{"time", "sky": "light rain", "code": 61, "temperature", "feels_like", "humidity", "clouds",
        "rain", "wind", "gust", "wind_from", "is_day"}`;
      - `hours`: the next 24, the current one first: `{"time", "sky", "code", "temperature", "rain",
        "rain_chance", "wind"}`. `rain` is what falls during that hour;
      - `days`: today first: `{"date", "sky", "code", "low", "high", "rain", "rain_chance", "wind", "gust",
        "sunrise", "sunset", "sun_hours"}`.

      `msg.rain` is the rain expected in the next 24 hours, and `msg.next_rain` the hour it starts
      (`"2026-12-26T22:00"`), or `null`.

    ### Configuration
    - **Latitude**, **Longitude** — the place, in degrees (north and east positive): `48.8566`, `2.3522`.
      `${LATITUDE}` reads it from an Env node.
    - **Days** — 1 to 14, today included.

    ### Details
    - Units: °C, mm, km/h, %. `wind_from` is in degrees from the north, clockwise (270 = from the west). Times are
      those of the place.
    - `code` is the WMO weather code, to choose an icon or your own words.
    - Status: `8.9 °C, light rain`.
    - An answer is used again for 10 minutes. The place is sent rounded to about 1 km.
    - The service is free for non-commercial use. Where you show its figures, it asks for a link to
      [Open-Meteo.com](https://open-meteo.com).
    """

    type = "weather-forecast"
    label = "Weather forecast"
    icon = "cloud-sun"

    class Config(Node.Config):
        latitude: str = place_field("Latitude", "48.8566")
        longitude: str = place_field("Longitude", "2.3522")
        days: int = Field(default=7, ge=1, le=14, title="Days")

    NOW: ClassVar[dict[str, str]] = {
        "time": "time",
        "code": "weather_code",
        "temperature": "temperature_2m",
        "feels_like": "apparent_temperature",
        "humidity": "relative_humidity_2m",
        "clouds": "cloud_cover",
        "rain": "precipitation",
        "wind": "wind_speed_10m",
        "gust": "wind_gusts_10m",
        "wind_from": "wind_direction_10m",
        "is_day": "is_day",
    }
    HOUR: ClassVar[dict[str, str]] = {
        "time": "time",
        "code": "weather_code",
        "temperature": "temperature_2m",
        "rain": "precipitation",
        "rain_chance": "precipitation_probability",
        "wind": "wind_speed_10m",
    }
    DAY: ClassVar[dict[str, str]] = {
        "date": "time",
        "code": "weather_code",
        "low": "temperature_2m_min",
        "high": "temperature_2m_max",
        "rain": "precipitation_sum",
        "rain_chance": "precipitation_probability_max",
        "wind": "wind_speed_10m_max",
        "gust": "wind_gusts_10m_max",
        "sunrise": "sunrise",
        "sunset": "sunset",
        "sun_hours": "sunshine_duration",
    }

    def query(self) -> dict[str, Any]:
        def names(keys: dict[str, str]) -> str:
            return ",".join(v for v in keys.values() if v != "time")

        return {
            "current": names(self.NOW),
            "hourly": names(self.HOUR),
            "daily": names(self.DAY),
            "forecast_days": self.config.days,
            "forecast_hours": 25,
        }

    def read(self, answer: dict[str, Any]) -> dict[str, Any]:
        cur, hourly, daily = answer["current"], answer["hourly"], answer["daily"]
        current = {k: cur[v] for k, v in self.NOW.items()}
        current["is_day"] = bool(current["is_day"])
        hours = []
        for i in range(len(hourly["time"]) - 1):
            hour = {k: hourly[v][i] for k, v in self.HOUR.items()}
            # Open-Meteo stamps the rain at the end of its hour: the one that starts now is in the next row
            hour["rain"], hour["rain_chance"] = (hourly[self.HOUR[k]][i + 1] for k in ("rain", "rain_chance"))
            hours.append(hour)
        days = [{k: daily[v][i] for k, v in self.DAY.items()} for i in range(len(daily["time"]))]
        for day in days:
            day["sun_hours"] = None if day["sun_hours"] is None else round(day["sun_hours"] / 3600, 1)
        for item in (current, *hours, *days):
            item["sky"] = SKY.get(item["code"], "unknown")
        self.status("green", f"{current['temperature']} °C, {current['sky']}")
        return {
            "payload": {"now": current, "hours": hours, "days": days},
            "rain": round(sum(h["rain"] or 0 for h in hours), 1),
            "next_rain": next((h["time"] for h in hours if (h["rain"] or 0) >= 0.1), None),
        }


class WeatherSolar(WeatherNode):
    """What your solar panels should produce: each day's kWh, the curve of today and the power expected now.

    From the sunshine forecast by [Open-Meteo](https://open-meteo.com), without an account or a key, for the
    tilt and the direction of your panels: to charge the car tomorrow rather than today, or start the water
    heater at the best hour.

    ### Inputs
    - Any message asks for the forecast.

    ### Outputs
    - **Forecast** — `payload` `{"2026-12-26": 3.2, "2026-12-27": 5.8}`, the kWh of each day, ready for a
      **Chart** of kind *bars*. With:
      - `today` and `tomorrow` (kWh; `tomorrow` is `null` with one day), `left` (kWh still to come today);
      - `now` (W), the mean power expected during this hour;
      - `best`, today's or tomorrow's strongest hour still to come: `{"time", "power"}`;
      - `curve`, today's: `{"08:00": 0, "09:00": 120, …}` in W, each hour by its start;
      - `hours`, the same for every day: `[{"time": "2026-12-26T09:00:00+01:00", "power": 120}, …]`.

    ### Configuration
    - **Latitude**, **Longitude** — the place, in degrees (north and east positive): `48.8566`, `2.3522`.
      `${LATITUDE}` reads it from an Env node.
    - **Peak power** — of all the panels, in kWp: 8 panels of 425 W are `3.4`.
    - **Tilt** — of the panels, from 0 (flat) to 90 (upright).
    - **Direction** — where they face, in degrees from the north, clockwise: 90 east, 180 south, 270 west.
    - **Losses** — cables, inverter, heat, dust. 14 % is usual: compare a few clear days with your real
      production, then adjust.
    - **Days** — 1 to 7, today included.

    ### Details
    - For panels in two directions, use two nodes and add their figures.
    - It knows neither the shadows of trees and buildings nor the limit of your inverter.
    - Status: `today 3.2 kWh, tomorrow 5.8 kWh`.
    - An answer is used again for 10 minutes. The place is sent rounded to about 1 km.
    - The service is free for non-commercial use. Where you show its figures, it asks for a link to
      [Open-Meteo.com](https://open-meteo.com).
    """

    type = "weather-solar"
    label = "Solar forecast"
    icon = "sun"

    class Config(Node.Config):
        latitude: str = place_field("Latitude", "48.8566")
        longitude: str = place_field("Longitude", "2.3522")
        peak: float = Field(default=3.0, gt=0, le=1000, title="Peak power (kWp)")
        tilt: float = Field(default=30, ge=0, le=90, title="Tilt (°)", hint="0 flat, 90 upright")
        direction: float = Field(default=180, ge=0, le=360, title="Direction (°)", hint="90 east, 180 south, 270 west")
        losses: float = Field(default=14, ge=0, le=90, title="Losses (%)")
        days: int = Field(default=3, ge=1, le=7, title="Days")

    def query(self) -> dict[str, Any]:
        return {
            "hourly": "global_tilted_irradiance",
            "tilt": self.config.tilt,
            "azimuth": self.config.direction - 180,  # Open-Meteo counts from the south
            "forecast_days": self.config.days + 1,  # the last hour of a day is stamped the day after
            "timeformat": "unixtime",
        }

    def read(self, answer: dict[str, Any]) -> dict[str, Any]:
        zone: tzinfo
        try:
            zone = ZoneInfo(answer["timezone"])
        except ZoneInfoNotFoundError:  # no time zone database on this machine
            zone = timezone(timedelta(seconds=answer["utc_offset_seconds"]))
        at = now().astimezone(zone)
        dates = [(at.date() + timedelta(days=i)).isoformat() for i in range(self.config.days)]
        factor = self.config.peak * (1 - self.config.losses / 100)  # W per W/m²: 1 kWp gives 1000 W at 1000 W/m²
        rows = []
        for end, sun in zip(answer["hourly"]["time"], answer["hourly"]["global_tilted_irradiance"], strict=True):
            start = datetime.fromtimestamp(end - 3600, zone)  # the figure is the mean of the hour before its stamp
            if start.date().isoformat() in dates:
                rows.append((start, sun * factor))
        kwh = dict.fromkeys(dates, 0.0)
        left = power = 0.0
        for start, watts in rows:
            kwh[start.date().isoformat()] += watts / 1000
            age = at.timestamp() - start.timestamp()
            if 0 <= age < 3600:
                power = watts
            if start.date() == at.date():
                left += watts / 1000 * min(1, max(0, 1 - age / 3600))
        if not rows:
            raise ValueError("no figures")
        days = {d: round(v, 1) for d, v in kwh.items()}
        today, tomorrow = days[dates[0]], days[dates[1]] if len(dates) > 1 else None
        soon = [r for r in rows if r[0].timestamp() + 3600 > at.timestamp() and r[0].date().isoformat() in dates[:2]]
        best = max(soon, key=lambda r: r[1], default=None)
        self.status("green", f"today {today} kWh" + ("" if tomorrow is None else f", tomorrow {tomorrow} kWh"))
        return {
            "payload": days,
            "today": today,
            "tomorrow": tomorrow,
            "left": round(left, 1),
            "now": round(power),
            "best": {"time": best[0].isoformat(), "power": round(best[1])} if best and best[1] > 0 else None,
            "curve": {f"{s:%H:%M}": round(w) for s, w in rows if s.date() == at.date()},
            "hours": [{"time": s.isoformat(), "power": round(w)} for s, w in rows],
        }


class WeatherNow(Node):
    """The weather now, on the dashboard: an icon, the temperature, the wind, the rain to come and the sun's hours.

    Wire it after a **Weather forecast** node: it asks for nothing itself.

    ### Inputs
    - The message of a **Weather forecast** node.

    ### Configuration
    - **Dashboard page** — the page where the card appears. Default `Home`.
    - **Label** — the title of the card.

    ### Details
    - At night, a moon takes the place of the sun.
    - The card is as fresh as the last message: ask for the forecast every hour or so.
    - The card names Open-Meteo, but a widget cannot hold a link: keep one on the page, as the example does.
    - A message without a forecast is an error, for a Catch node, and the card keeps what it shows.
    """

    type = "weather-now"
    label = "Weather now"
    category = "dashboard"
    icon = "cloud-sun"
    widget = "html:weather/now"
    outputs = 0

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Weather", title="Label")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        try:
            now, today = msg["payload"]["now"], msg["payload"]["days"][0]
            shown = {k: now[k] for k in WeatherForecast.NOW} | {
                k: today[k] for k in ("low", "high", "sunrise", "sunset")
            }
            shown |= {"sky": now["sky"], "rain_24h": msg.get("rain"), "next_rain": msg.get("next_rain")}
        except (KeyError, TypeError, IndexError):
            raise ValueError("wire a Weather forecast node to this one: the message has no forecast") from None
        self.ui.set(shown)
        self.status("green", f"{shown['temperature']} °C, {shown['sky']}")


NODES = [WeatherForecast, WeatherSolar, WeatherNow]
