"""The two nodes on a fake Open-Meteo."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import pytest
from pydantic import ValidationError
from wirefly.testing import NodeHarness

import weather_nodes as w

PARIS = ZoneInfo("Europe/Paris")
NOON = datetime(2026, 6, 20, 12, 30, tzinfo=PARIS)
PLACE = {"latitude": "48.8566", "longitude": "2.3522"}


class Fake:
    """Open-Meteo: 1000 W/m² from 10:00 to 14:00 each day, 1 mm of rain between 15:00 and 16:00."""

    def __init__(self, day: date = date(2026, 6, 20), zone: str = "Europe/Paris") -> None:
        self.calls: list[httpx.Request] = []
        self.answer: httpx.Response | Exception | None = None
        self.day, self.zone = day, zone

    def __call__(self, r: httpx.Request) -> httpx.Response:
        self.calls.append(r)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer or httpx.Response(200, json=self.body(r.url.params))

    def body(self, p: httpx.QueryParams) -> dict[str, Any]:
        days = int(p["forecast_days"])
        out: dict[str, Any] = {"timezone": self.zone, "utc_offset_seconds": 7200}
        if "tilt" in p:
            zone = ZoneInfo(self.zone)
            first = datetime(self.day.year, self.day.month, self.day.day, tzinfo=zone).timestamp()
            last = datetime.combine(self.day + timedelta(days=days), datetime.min.time(), zone).timestamp()
            stamps = list(range(int(first), int(last), 3600))
            sun = [1000.0 if 10 <= datetime.fromtimestamp(s - 3600, zone).hour < 14 else 0.0 for s in stamps]
            return {**out, "hourly": {"time": stamps, "global_tilted_irradiance": sun}}
        hours = [datetime(2026, 6, 20, 12) + timedelta(hours=i) for i in range(int(p["forecast_hours"]))]
        rain = [1.0 if h.hour == 16 else 0.0 for h in hours]  # stamped at the end of its hour
        fixed: dict[str, Any] = {"weather_code": 61, "sunshine_duration": 5400.0, "is_day": 1}

        def cols(names: str, n: int) -> dict[str, Any]:
            return {k: [fixed.get(k, 20.5)] * n for k in names.split(",")}

        return {
            **out,
            "current": {"time": "2026-06-20T12:30", **{k: fixed.get(k, 20.5) for k in p["current"].split(",")}},
            "hourly": {
                **cols(p["hourly"], len(hours)),
                "time": [f"{h:%Y-%m-%dT%H:%M}" for h in hours],
                "precipitation": rain,
                "precipitation_probability": [int(90 * x) for x in rain],
            },
            "daily": {
                **cols(p["daily"], days),
                "time": [(self.day + timedelta(days=i)).isoformat() for i in range(days)],
            },
        }


@pytest.fixture
def fake(monkeypatch) -> Fake:
    f = Fake()
    monkeypatch.setattr(w.WeatherNode, "transport", httpx.MockTransport(f))
    monkeypatch.setattr(w, "now", lambda: NOON.astimezone(UTC))
    return f


async def ask(cls: type, **config: Any) -> tuple[dict[str, Any], NodeHarness]:
    h = NodeHarness(cls, {**PLACE, **config})
    await h.start()
    await h.input({"topic": "t", "payload": "old", "kept": 1})
    [(port, msg)] = h.sent
    assert port == 0 and msg["topic"] == "t" and msg["kept"] == 1
    return msg, h


BOTH = pytest.mark.parametrize("cls", [w.WeatherForecast, w.WeatherSolar])


async def test_the_forecast(fake) -> None:
    msg, h = await ask(w.WeatherForecast, days=3)
    p = msg["payload"]
    assert p["now"]["temperature"] == 20.5 and p["now"]["sky"] == "light rain" and p["now"]["is_day"] is True
    assert [d["date"] for d in p["days"]] == ["2026-06-20", "2026-06-21", "2026-06-22"]
    assert p["days"][0]["sun_hours"] == 1.5 and p["days"][0]["code"] == 61
    assert len(p["hours"]) == 24 and p["hours"][0]["time"] == "2026-06-20T12:00"
    assert "20.5 °C, light rain" in h.status.values()


async def test_the_rain_belongs_to_the_hour_it_falls_in(fake) -> None:
    msg, _ = await ask(w.WeatherForecast)
    wet = [(h["time"], h["rain"], h["rain_chance"]) for h in msg["payload"]["hours"] if h["rain"]]
    assert wet == [("2026-06-20T15:00", 1.0, 90)]
    assert msg["rain"] == 1.0 and msg["next_rain"] == "2026-06-20T15:00"


async def test_no_rain_missing_figures_and_an_unknown_code(fake) -> None:
    await ask(w.WeatherForecast)
    body = fake.body(fake.calls[0].url.params)
    body["hourly"]["precipitation"] = [None] * 25
    body["daily"]["sunshine_duration"] = [None] * 7
    body["current"]["weather_code"] = 12
    fake.answer = httpx.Response(200, json=body)
    msg, _ = await ask(w.WeatherForecast)
    assert msg["rain"] == 0 and msg["next_rain"] is None
    assert msg["payload"]["days"][0]["sun_hours"] is None and msg["payload"]["now"]["sky"] == "unknown"


async def test_the_solar_forecast(fake) -> None:
    msg, h = await ask(w.WeatherSolar, peak=2, losses=10, days=2)
    assert msg["payload"] == {"2026-06-20": 7.2, "2026-06-21": 7.2}  # 4 h × 2 kWp × 0.9
    assert (msg["today"], msg["tomorrow"], msg["now"]) == (7.2, 7.2, 1800)
    assert msg["left"] == 2.7  # half of this hour, and the next one
    assert msg["best"] == {"time": "2026-06-20T12:00:00+02:00", "power": 1800}
    assert len(msg["curve"]) == 24 and msg["curve"]["09:00"] == 0 and msg["curve"]["10:00"] == 1800
    assert msg["curve"]["13:00"] == 1800 and msg["curve"]["14:00"] == 0
    assert len(msg["hours"]) == 48
    assert "today 7.2 kWh, tomorrow 7.2 kWh" in h.status.values()


async def test_the_evening_looks_at_tomorrow(fake, monkeypatch) -> None:
    monkeypatch.setattr(w, "now", lambda: NOON.replace(hour=22).astimezone(UTC))
    msg, _ = await ask(w.WeatherSolar, days=2)
    assert msg["left"] == 0 and msg["now"] == 0 and msg["best"]["time"] == "2026-06-21T10:00:00+02:00"
    msg, _ = await ask(w.WeatherSolar, days=1)
    assert msg["tomorrow"] is None and msg["best"] is None


@pytest.mark.parametrize(("day", "hours"), [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)])
async def test_the_days_the_clocks_change(fake, monkeypatch, day, hours) -> None:
    fake.day = day
    at = datetime(day.year, day.month, day.day, 12, 30, tzinfo=PARIS)
    monkeypatch.setattr(w, "now", lambda: at.astimezone(UTC))
    msg, _ = await ask(w.WeatherSolar, peak=1, losses=0, days=2)
    assert msg["payload"] == {day.isoformat(): 4.0, (day + timedelta(days=1)).isoformat(): 4.0}
    assert len(msg["hours"]) == hours + 24 and msg["left"] == 1.5


async def test_without_a_time_zone_database(fake, monkeypatch) -> None:
    def missing(name: str) -> None:
        raise ZoneInfoNotFoundError(name)

    monkeypatch.setattr(w, "ZoneInfo", missing)
    msg, _ = await ask(w.WeatherSolar, peak=1, losses=0)
    assert msg["today"] == 4.0


async def test_what_is_asked(fake) -> None:
    await ask(w.WeatherSolar, direction=90, tilt=20, days=2)
    p = fake.calls[0].url.params
    assert (p["latitude"], p["longitude"]) == ("48.86", "2.35")  # rounded: not the house
    assert (float(p["azimuth"]), float(p["tilt"]), p["forecast_days"]) == (-90, 20, "3")


@BOTH
async def test_an_answer_is_used_again_for_ten_minutes(fake, monkeypatch, cls) -> None:
    _, h = await ask(cls)
    await h.input({"payload": 2})
    assert len(fake.calls) == 1 and len(h.sent) == 2
    monkeypatch.setattr(w, "KEEP", 0)
    await h.input({"payload": 3})
    assert len(fake.calls) == 2


@BOTH
@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (httpx.Response(400, json={"error": True, "reason": "Too far"}), "refuses: Too far"),
        (httpx.Response(429, json={"error": True, "reason": "Daily limit exceeded"}), "Daily limit exceeded"),
        (httpx.Response(502, text="<html>"), "HTTP 502"),
        (httpx.Response(500, json=[1]), "HTTP 500"),
        (httpx.Response(200, json={}), "not the expected one"),
        (httpx.Response(200, json=[]), "not the expected one"),
        (httpx.Response(200, text="hello"), "not the expected one"),
        (httpx.ConnectTimeout("x"), "does not answer (ConnectTimeout)"),
    ],
)
async def test_errors_then_it_recovers(fake, cls, answer, text) -> None:
    h = NodeHarness(cls, PLACE)
    await h.start()
    fake.answer = answer
    with pytest.raises(w.WeatherError) as err:
        await h.input({"payload": 1})
    assert text in str(err.value) and str(err.value) in h.status.values() and h.sent == []
    fake.answer = None
    await h.input({"payload": 1})
    assert len(h.sent) == 1 and "green" in h.status.values()


async def test_solar_figures_that_are_null_are_an_error_not_a_zero(fake) -> None:
    fake.answer = httpx.Response(
        200,
        json={
            "timezone": "Europe/Paris",
            "utc_offset_seconds": 7200,
            "hourly": {"time": [int(NOON.timestamp())], "global_tilted_irradiance": [None]},
        },
    )
    h = NodeHarness(w.WeatherSolar, PLACE)
    await h.start()
    with pytest.raises(w.WeatherError):
        await h.input({"payload": 1})


@BOTH
@pytest.mark.parametrize(
    ("lat", "lon", "text"),
    [
        ("", "", "give the latitude"),
        ("48", " ", "give the latitude"),
        ("north", "2", "latitude is not a number"),
        ("91", "2", "latitude must be"),
        ("nan", "2", "latitude must be"),
        ("48", "181", "longitude must be"),
    ],
)
async def test_a_wrong_place_is_said_at_once(fake, cls, lat, lon, text) -> None:
    h = NodeHarness(cls, {"latitude": lat, "longitude": lon})
    await h.start()
    assert any(text in v for v in h.status.values()) and "red" in h.status.values()
    with pytest.raises(w.WeatherError, match=text):
        await h.input({"payload": 1})
    assert fake.calls == []


async def test_a_comma_in_the_place(fake) -> None:
    await ask(w.WeatherForecast, latitude="48,8566")
    assert fake.calls[0].url.params["latitude"] == "48.86"


@pytest.mark.parametrize(
    ("cls", "config"),
    [
        (w.WeatherForecast, {"days": 0}),
        (w.WeatherForecast, {"days": 15}),
        (w.WeatherSolar, {"days": 8}),
        (w.WeatherSolar, {"peak": 0}),
        (w.WeatherSolar, {"tilt": 91}),
        (w.WeatherSolar, {"direction": 361}),
        (w.WeatherSolar, {"losses": 91}),
    ],
)
def test_settings_out_of_range(cls, config) -> None:
    with pytest.raises(ValidationError):
        cls.Config.model_validate(config)


async def test_the_widget_shows_the_forecast(fake) -> None:
    msg, _ = await ask(w.WeatherForecast)
    h = NodeHarness(w.WeatherNow, {})
    await h.start()
    await h.input(msg)
    v = h.node.ui.value
    assert (v["temperature"], v["sky"], v["code"], v["is_day"]) == (20.5, "light rain", 61, True)
    assert (v["low"], v["high"], v["rain_24h"], v["next_rain"]) == (20.5, 20.5, 1.0, "2026-06-20T15:00")
    assert {"sunrise", "sunset"} <= set(v) and h.sent == []
    assert "20.5 °C, light rain" in h.status.values()


@pytest.mark.parametrize("payload", [None, 3, "x", [], {}, {"now": {}, "days": []}, {"now": {"sky": 1}, "days": [{}]}])
async def test_the_widget_refuses_something_else_and_keeps_its_card(fake, payload) -> None:
    msg, _ = await ask(w.WeatherForecast)
    h = NodeHarness(w.WeatherNow, {})
    await h.start()
    await h.input(msg)
    before = h.node.ui.value
    with pytest.raises(ValueError, match="wire a Weather forecast"):
        await h.input({"payload": payload})
    assert h.node.ui.value == before
