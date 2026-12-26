# Wirefly — Weather

The weather forecast in Wirefly, and what your solar panels should produce: skip the watering when rain is coming,
close the awning before the wind, charge the car tomorrow rather than today. No account, no key, and the pack installs
nothing.

The figures come from [Open-Meteo](https://open-meteo.com), free for **non-commercial** use. Its data is under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): where you show it, keep a link to Open-Meteo.com, as the
example does. This pack is not affiliated with it.

## Install

In Wirefly: **Manage palette** › **Install** › *From git*, and give
`https://github.com/wirefly-dev/wirefly-weather`. The nodes appear in the palette's **Weather** category.

Put your `LATITUDE` and `LONGITUDE` in an **Env** node, to give them once for every node. They are sent to Open-Meteo
rounded to about 1 km.

## Nodes

Any message asks for the forecast. An answer is used again for 10 minutes; once an hour is enough.

### Weather forecast

![The forecast, asked for every hour and shown on the dashboard](docs/nodes/weather-forecast.png)

`payload` has `now`, `hours` (the next 24) and `days` (up to 14): the sky in words and as a WMO code, temperatures, rain
and its probability, wind and gusts, sunrise and sunset.

For day or night and the sun's times as a condition or a trigger, see the
[Sun & calendar](https://github.com/wirefly-dev/wirefly-sun-calendar) pack: it computes them without a network.

For a **Switch**, `msg.rain` is the rain expected in the next 24 hours (mm), and `msg.next_rain` the hour it starts, or
`null`.

### Weather now

![The card, wired after the forecast, and its settings](docs/nodes/weather-now.png)

A dashboard card, wired after **Weather forecast**: the sky as an icon (a moon at night), the temperature, the wind, the
rain to come, sunrise and sunset. A widget cannot hold a link: keep one to Open-Meteo.com on the page, as the example
does.

### Solar forecast

![The settings: the place, the panels, their tilt and direction](docs/nodes/weather-solar.png)

Give the peak power of your panels, their tilt and the direction they face. `payload` is
`{"2026-12-26": 3.2, "2026-12-27": 5.8}`, the kWh of each day, ready for a **Chart** of kind *bars*. With:

- `today`, `tomorrow`, and `left`, the kWh still to come today;
- `now`, the power expected at this hour (W), and `best`, the strongest hour to come;
- `curve`, today's, and `hours`, every day's.

It knows neither the shadows nor the limit of your inverter. Compare a few clear days with your real production, and
adjust **Losses**. For panels in two directions, use two nodes.

## Example flow

`examples/weather.yaml` is a page with the weather now, the next days, the expected production and what is left of today. Set `LATITUDE`
and `LONGITUDE` first, and describe your panels in **Solar forecast**. Then place the four
widgets on the **Weather** page, with **Edit layout**.

```bash
cp examples/weather.yaml <project>/flows/
```

It is also in **New flow from a template**, once the pack is installed.

## Test flows

`examples/tests` asks the real Open-Meteo for the weather in Paris, in 2 calls. There is nothing to set: deploy, then run
the **Tests** tab. Three lights turn green.

```bash
cp -r examples/tests/{flows,dashboard.yaml,wirefly.yaml} <project>/   # an empty project: they replace its flows
```

## Development

Wirefly is expected next to this folder (`../wirefly`).

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run wirefly pack check
uv run pytest
OPEN_METEO=1 uv run pytest tests/test_flows.py   # the test flows on the real service
```

- `weather_nodes.py`: the nodes.
- `widgets/now.html`: the card.
- `examples/`: the example and the test flows.
- `wirefly-pack.toml`: what Wirefly reads to install the pack.

## License

MIT
