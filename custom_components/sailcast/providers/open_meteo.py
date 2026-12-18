"""Open-Meteo: the forecast from four models, marine data, spread and the wind map.

One request covers every spot. Times are requested as Unix seconds in UTC,
with a day of past hours so the timeline can start at local midnight
anywhere, and a day more ahead so the week's last local day is whole
anywhere too. Spots and buoys are on the water, so their data comes from the
models' sea cells: left to itself, Open-Meteo picks a cell on land, where the
wind is often much lighter. Buoys and airports get a lighter forecast of
their own, so their readings can be compared with the forecast for the same
place; an airport's comes from land. The ECMWF ensemble's spread comes from
its ensemble mean, which costs one variable. The wind map's grid is one
request for all its points, from Open-Meteo's best model for the place and
the cell nearest each point, with no past hours. The ocean model's sea level,
which includes the tide, stands in for tide predictions where a spot has none,
and its currents, which include the tide's, for current predictions. Marine
speeds are asked for in knots, which only changes the currents'.
What each model forecast a day ahead for the past two weeks, from the
Previous Runs API, goes with what was measured, to show how they did.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import aiohttp

from . import ProviderError, fetch_json, finite, from_unix

FORECAST_URL: Final = "https://api.open-meteo.com/v1/forecast"
MARINE_URL: Final = "https://marine-api.open-meteo.com/v1/marine"
ENSEMBLE_URL: Final = "https://ensemble-api.open-meteo.com/v1/ensemble"
PREVIOUS_URL: Final = "https://previous-runs-api.open-meteo.com/v1/forecast"
# The wind each model forecast for an hour the day before: from about 24 to
# 47 hours ahead, the forecast a sailor plans the next day with.
PREVIOUS_VARIABLE: Final = "wind_speed_10m_previous_day1"
PREVIOUS_DAYS: Final = 14
SPREAD_MODEL: Final = "ecmwf_ifs025_ensemble_mean"

# ECMWF IFS (9 km), GFS (HRRR for about 40 hours in the US) and ICON: every
# value comes from these three.
GLOBAL_MODELS: Final = ("ecmwf_ifs", "ncep_gfs_seamless", "dwd_icon_seamless")
# Canada's GEM (HRDPS, 2.5 km, for two days in Canada) joins them for wind
# speed only. Against 16 buoys and platforms in the US, Canada and the North
# Sea over 30 to 46 days in late 2026, it brought the median closer to what
# was measured everywhere: about 0.3 kt in Canada and 0.1 kt elsewhere, and
# never worse by 0.1 kt or more at any station. Its other values weren't
# tested, so they aren't used.
WIND_MODEL: Final = "gem_seamless"
MODELS: Final = (*GLOBAL_MODELS, WIND_MODEL)
FORECAST_VARIABLES: Final = (
    "wind_speed_10m",
    "wind_gusts_10m",
    "wind_direction_10m",
    "temperature_2m",
    "precipitation_probability",
    "weather_code",
    "visibility",
    "cape",
)
MARINE_VARIABLES: Final = (
    "wave_height",
    "wave_period",
    "wave_direction",
    "sea_surface_temperature",
    # From an ocean model of about 8 km, with the tide's currents: the
    # direction is where the water flows to. It reads low in channels, bay
    # entrances and harbors, where it can't see how the land squeezes the
    # flow: in late 2026 it gave a third to half of NOAA's predicted peaks in
    # The Race and at the Golden Gate, and a tenth at San Diego Bay's
    # entrance, though its turns came at about the right times.
    "ocean_current_velocity",
    "ocean_current_direction",
)
WIND_VARIABLES: Final = ("wind_speed_10m", "wind_direction_10m", "wind_gusts_10m")
# What buoys and airports read, for comparing with the forecast there.
NEARBY_VARIABLES: Final = (
    "wind_speed_10m",
    "wind_gusts_10m",
    "wind_direction_10m",
    "temperature_2m",
)
BUOY_VARIABLES: Final = ("wave_height", "wave_period", "sea_surface_temperature")
SPREAD_VARIABLE: Final = "wind_speed_10m_spread"
# Above mean sea level, from an 8 km ocean model: rough near the coast.
SEA_LEVEL_VARIABLE: Final = "sea_level_height_msl"
PAST_DAYS: Final = 1
# A week of local days. Open-Meteo's days are UTC days, so west of UTC the
# seventh local day runs on into an eighth UTC day.
FORECAST_DAYS: Final = 8
# The wind map's week, from now.
WIND_DAYS: Final = 7
NEARBY_DAYS: Final = 1

type Values = tuple[float | None, ...]


@dataclass(frozen=True, slots=True)
class Forecast:
    """One place's hourly forecast.

    `values[variable]` holds one series per model: wind speed's in the order
    of MODELS, and every other variable's in the order of GLOBAL_MODELS.
    """

    times: tuple[datetime, ...]
    values: Mapping[str, tuple[Values, ...]]

    def at(self, variable: str, index: int) -> Values:
        """Return each model's value of a variable for one hour."""
        return tuple(series[index] for series in self.values[variable])


@dataclass(frozen=True, slots=True)
class Marine:
    """One place's hourly marine forecast."""

    times: tuple[datetime, ...]
    values: Mapping[str, Values]


@dataclass(frozen=True, slots=True)
class Spread:
    """The ECMWF ensemble's hourly wind spread at one place.

    Each value is one standard deviation of the ensemble's wind, in knots.
    """

    times: tuple[datetime, ...]
    values: Values


@dataclass(frozen=True, slots=True)
class WindPoints:
    """Hourly wind at many points: one series per point for each variable.

    Speeds are in knots, and directions in degrees the wind comes from.
    """

    times: tuple[datetime, ...]
    speed: tuple[Values, ...]
    direction: tuple[Values, ...]
    gust: tuple[Values, ...]


def calls(variables: int, points: int, days: int = PAST_DAYS + FORECAST_DAYS) -> float:
    """Return how many calls Open-Meteo counts for a request.

    Each place counts max(1, V/10 x max(1, D/14)), where V is the number of
    variables times models.
    """
    return points * max(1.0, variables / 10 * max(1.0, days / 14))


def forecast_calls(points: int) -> float:
    """Return the calls counted for one forecast request."""
    return calls(len(FORECAST_VARIABLES) * len(MODELS), points)


def marine_calls(points: int) -> float:
    """Return the calls counted for one marine request."""
    return calls(len(MARINE_VARIABLES), points)


def wind_calls(points: int) -> float:
    """Return the calls counted for one wind grid request."""
    return calls(len(WIND_VARIABLES), points, WIND_DAYS)


def nearby_calls(points: int) -> float:
    """Return the calls counted for the forecast at buoys and airports."""
    return calls(len(NEARBY_VARIABLES) * len(MODELS), points, PAST_DAYS + NEARBY_DAYS)


def buoy_calls(points: int) -> float:
    """Return the calls counted for marine data at buoys."""
    return calls(len(BUOY_VARIABLES), points, PAST_DAYS + NEARBY_DAYS)


def previous_calls(points: int) -> float:
    """Return the calls counted for the models' past day-ahead wind."""
    return calls(len(MODELS), points, PREVIOUS_DAYS + 1)


def spread_calls(points: int) -> float:
    """Return the calls counted for one ensemble spread request."""
    return calls(1, points)


def sea_level_calls(points: int) -> float:
    """Return the calls counted for one sea level request."""
    return calls(1, points)


async def async_get_forecast(
    session: aiohttp.ClientSession, points: Sequence[tuple[float, float]]
) -> list[Forecast]:
    """Return the hourly forecast for each point, from the nearest sea."""
    payload = await fetch_json(
        session,
        FORECAST_URL,
        _params(points, FORECAST_VARIABLES)
        | {
            "models": ",".join(MODELS),
            "wind_speed_unit": "kn",
            "cell_selection": "sea",
        },
    )
    return parse_forecast(payload, len(points))


async def async_get_nearby(
    session: aiohttp.ClientSession,
    points: Sequence[tuple[float, float]],
    *,
    sea: bool,
) -> list[Forecast]:
    """Return today's wind and air temperature from the models at each point.

    Buoys' comes from the nearest sea (`sea`), and airports' from land.
    """
    payload = await fetch_json(
        session,
        FORECAST_URL,
        _params(points, NEARBY_VARIABLES)
        | {
            "models": ",".join(MODELS),
            "wind_speed_unit": "kn",
            "forecast_days": NEARBY_DAYS,
            "cell_selection": "sea" if sea else "land",
        },
    )
    return parse_forecast(payload, len(points), NEARBY_VARIABLES)


async def async_get_previous(
    session: aiohttp.ClientSession, point: tuple[float, float], *, sea: bool
) -> Forecast:
    """Return each model's day-ahead wind for the past two weeks at a point.

    It's the wind speed only, in the order of MODELS, from the sea or land
    cell as the place's readings are.
    """
    payload = await fetch_json(
        session,
        PREVIOUS_URL,
        _params([point], (PREVIOUS_VARIABLE,))
        | {
            "models": ",".join(MODELS),
            "wind_speed_unit": "kn",
            "past_days": PREVIOUS_DAYS,
            "forecast_days": 1,
            "cell_selection": "sea" if sea else "land",
        },
    )
    return parse_previous(payload)


def parse_previous(payload: Any) -> Forecast:
    """Read the models' past day-ahead wind for one place."""
    (place,) = _places(payload, 1)
    hourly = place["hourly"]
    return Forecast(
        times=_times(hourly),
        values={
            "wind_speed_10m": tuple(
                _series(hourly, f"{PREVIOUS_VARIABLE}_{model}") for model in MODELS
            )
        },
    )


async def async_get_marine(
    session: aiohttp.ClientSession, points: Sequence[tuple[float, float]]
) -> list[Marine]:
    """Return the hourly marine forecast for each point, from the nearest sea."""
    payload = await fetch_json(
        session,
        MARINE_URL,
        _params(points, MARINE_VARIABLES)
        | {"cell_selection": "sea", "wind_speed_unit": "kn"},
    )
    return parse_marine(payload, len(points))


async def async_get_buoy_marine(
    session: aiohttp.ClientSession, points: Sequence[tuple[float, float]]
) -> list[Marine]:
    """Return today's wave height, mean period and water temperature at each buoy."""
    payload = await fetch_json(
        session,
        MARINE_URL,
        _params(points, BUOY_VARIABLES)
        | {"cell_selection": "sea", "forecast_days": NEARBY_DAYS},
    )
    return parse_marine(payload, len(points), BUOY_VARIABLES)


async def async_get_spread(
    session: aiohttp.ClientSession, points: Sequence[tuple[float, float]]
) -> list[Spread]:
    """Return the ECMWF ensemble's wind spread at each point, from the nearest sea."""
    payload = await fetch_json(
        session,
        ENSEMBLE_URL,
        _params(points, (SPREAD_VARIABLE,))
        | {"models": SPREAD_MODEL, "wind_speed_unit": "kn", "cell_selection": "sea"},
    )
    return [
        Spread(_times(place["hourly"]), _series(place["hourly"], SPREAD_VARIABLE))
        for place in _places(payload, len(points))
    ]


async def async_get_sea_level(
    session: aiohttp.ClientSession, points: Sequence[tuple[float, float]]
) -> list[tuple[tuple[datetime, float], ...]]:
    """Return the hourly sea level at each point, from the nearest sea, in meters."""
    payload = await fetch_json(
        session,
        MARINE_URL,
        _params(points, (SEA_LEVEL_VARIABLE,)) | {"cell_selection": "sea"},
    )
    return [
        tuple(
            (when, value)
            for when, value in zip(
                _times(place["hourly"]),
                _series(place["hourly"], SEA_LEVEL_VARIABLE),
                strict=True,
            )
            if value is not None
        )
        for place in _places(payload, len(points))
    ]


async def async_get_wind(
    session: aiohttp.ClientSession, points: Sequence[tuple[float, float]]
) -> WindPoints:
    """Return the hourly wind at each point, from now for a week.

    Each point's comes from the cell nearest it, on land or sea.
    """
    payload = await fetch_json(
        session,
        FORECAST_URL,
        _params(points, WIND_VARIABLES)
        | {
            "past_days": 0,
            "forecast_days": WIND_DAYS,
            "wind_speed_unit": "kn",
            "cell_selection": "nearest",
        },
    )
    return parse_wind(payload, len(points))


def parse_forecast(
    payload: Any, count: int, variables: Sequence[str] = FORECAST_VARIABLES
) -> list[Forecast]:
    """Read a forecast response for `count` points."""
    forecasts = []
    for place in _places(payload, count):
        hourly = place["hourly"]
        forecasts.append(
            Forecast(
                times=_times(hourly),
                values={
                    variable: tuple(
                        _series(hourly, f"{variable}_{model}")
                        for model in models_for(variable)
                    )
                    for variable in variables
                },
            )
        )
    return forecasts


def models_for(variable: str) -> tuple[str, ...]:
    """Return the models a variable is read from."""
    return MODELS if variable == "wind_speed_10m" else GLOBAL_MODELS


def parse_marine(
    payload: Any, count: int, variables: Sequence[str] = MARINE_VARIABLES
) -> list[Marine]:
    """Read a marine response for `count` points."""
    return [
        Marine(
            times=_times(place["hourly"]),
            values={
                variable: _series(place["hourly"], variable) for variable in variables
            },
        )
        for place in _places(payload, count)
    ]


def parse_wind(payload: Any, count: int) -> WindPoints:
    """Read a wind response for `count` points."""
    places = _places(payload, count)
    times = _times(places[0]["hourly"])
    if any(len(place["hourly"]["time"]) != len(times) for place in places):
        raise ProviderError("Open-Meteo returned points with different hours")
    return WindPoints(
        times=times,
        speed=tuple(_series(place["hourly"], "wind_speed_10m") for place in places),
        direction=tuple(
            _series(place["hourly"], "wind_direction_10m") for place in places
        ),
        gust=tuple(_series(place["hourly"], "wind_gusts_10m") for place in places),
    )


def _params(
    points: Sequence[tuple[float, float]], variables: Sequence[str]
) -> dict[str, str | int | float]:
    # A wind map panned round the world can ask for longitudes past 180°.
    return {
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in points),
        "longitude": ",".join(f"{(lon + 180) % 360 - 180:.4f}" for _, lon in points),
        "hourly": ",".join(variables),
        "timeformat": "unixtime",
        "timezone": "GMT",
        "past_days": PAST_DAYS,
        "forecast_days": FORECAST_DAYS,
    }


def _places(payload: Any, count: int) -> list[dict[str, Any]]:
    """Return the per-place results; a single place comes back unwrapped.

    Each place's hours must come as a list of times.
    """
    places = payload if isinstance(payload, list) else [payload]
    if len(places) != count or not all(
        isinstance(place, dict)
        and isinstance(place.get("hourly"), dict)
        and isinstance(place["hourly"].get("time"), list)
        for place in places
    ):
        raise ProviderError(f"Open-Meteo returned {len(places)} places, not {count}")
    return places


def _times(hourly: Mapping[str, Any]) -> tuple[datetime, ...]:
    try:
        return tuple(from_unix(seconds) for seconds in hourly["time"])
    except (KeyError, TypeError, ValueError) as err:
        raise ProviderError(f"Open-Meteo returned unreadable times: {err}") from err


def _series(hourly: Mapping[str, Any], key: str) -> Values:
    """Return one series, or nothing for each hour if the model lacks it.

    NaN and infinite values are missing, like nulls.
    """
    values = hourly.get(key)
    if values is None:
        return (None,) * len(hourly["time"])
    if not isinstance(values, list) or len(values) != len(hourly["time"]):
        raise ProviderError(f"Open-Meteo returned a short series for {key}")
    try:
        return tuple(None if value is None else finite(value) for value in values)
    except (TypeError, ValueError) as err:
        raise ProviderError(f"Open-Meteo returned odd values for {key}") from err
