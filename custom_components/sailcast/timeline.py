"""The hourly conditions timeline, one per spot.

Every source is turned into one list of hours. Values are in SI units, except
wind and current, which are in knots because every threshold is set in knots.
Local corrections come after: readings nudge the next few hours, the current
turns the wind over the ground into the wind on the water, then waves are
worked out for the spot's shelter.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, time, timedelta, tzinfo
import math
import statistics
from typing import TYPE_CHECKING, Any

from astral import Observer
from astral.sun import elevation, sunrise, sunset

from .geo import mean_direction, relative_wind
from .limits import warning_until
from .nowcast import Adjustment, Observation, Strike, latest, lightning, nudge
from .waves import shelter

if TYPE_CHECKING:
    from .providers import Tides
    from .providers.noaa_coops import Currents
    from .providers.open_meteo import Forecast, Marine, Spread

HOUR = timedelta(hours=1)
# How often the sun is looked at where astral finds no sunrise or sunset.
SUN_STEP = timedelta(minutes=10)


@dataclass(frozen=True, slots=True, kw_only=True)
class Alert:
    """An official warning for a zone or pin, in effect from start to end.

    `issued` and `issuer` say when and by whom, and `details` the warning's
    own description and advice, where the provider asks for them to be shown.
    """

    event: str
    zone: str
    start: datetime
    end: datetime
    headline: str | None = None
    issued: datetime | None = None
    issuer: str | None = None
    details: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Hour:
    """The conditions at a spot for the hour that begins at `start`.

    Wind is the median of the forecast models (with four, the mean of the
    middle two), and `wind_models` keeps each model's value in the order of
    open_meteo.MODELS; the other values come from the three global models
    only. `wind_spread` is the ECMWF ensemble's
    spread (one standard deviation). The current's direction is where the
    water flows to, and `current_source` says where it comes from: from a
    NOAA station ("noaa") it's positive on the flood and negative on the ebb;
    from the ocean model at the pin ("model"), which knows no flood or ebb,
    it's the speed. Where the current is known, wind, gusts, their direction
    and each model's wind are what a boat feels on the moving water (see
    `localize`), and `ground_wind` and `ground_gust` keep the wind and gusts
    over the ground, as forecast and as readings nudged them. Tide heights
    are above the station's chart datum. `wave_source` says where the waves
    come from, `adjusted` lists the fields readings have nudged, and
    `visibility_measured` says the visibility was read, not forecast.
    `lightning` is how far away (km) a lightning strike was, when one close
    enough makes the hour dangerous.
    """

    start: datetime
    daylight: bool
    wind: float
    gust: float
    wind_direction: float
    wind_models: tuple[float | None, ...] = ()
    temperature: float | None = None
    rain_chance: float | None = None
    weather_code: int | None = None
    visibility: float | None = None
    cape: float | None = None
    wave_height: float | None = None
    wave_period: float | None = None
    wave_direction: float | None = None
    water_temperature: float | None = None
    tide_height: float | None = None
    tide_rising: bool | None = None
    current: float | None = None
    current_direction: float | None = None
    current_source: str | None = None
    ground_wind: float | None = None
    ground_gust: float | None = None
    alerts: tuple[Alert, ...] = ()
    wind_spread: float | None = None
    wave_source: str | None = None
    adjusted: tuple[str, ...] = ()
    visibility_measured: bool = False
    lightning: float | None = None


@dataclass(frozen=True, slots=True)
class Daylight:
    """Sunrise and sunset on a date in a time zone, in UTC to the minute.

    Where the sun doesn't set, they're the day's two midnights; where it
    doesn't rise, they're both noon.
    """

    date: date
    sunrise: datetime
    sunset: datetime
    zone: tzinfo

    def covers(self, hour: datetime) -> bool:
        """Return whether most of the hour that begins then is in daylight."""
        return self.sunrise <= hour + HOUR / 2 < self.sunset


def daylight(latitude: float, longitude: float, day: date, zone: tzinfo) -> Daylight:
    """Return sunrise and sunset at a place on a local date.

    Of the sun's times up around the date, the one that covers most of the
    local day counts, so a spot far from the time zone gets its own day.
    Near the polar day and night, where astral finds no sunrise or sunset,
    the sun is looked at every few minutes instead. Either way the times
    err toward dark: an hour in the dark never counts as daylight.
    """
    observer = Observer(latitude, longitude)
    start = _utc(datetime.combine(day, time(), zone))
    end = _utc(datetime.combine(day + timedelta(days=1), time(), zone))
    spans = []
    missing = False
    for offset in (-1, 0, 1):
        when = day + timedelta(days=offset)
        try:
            rise = sunrise(observer, when, tzinfo=zone)
            fall = sunset(observer, when, tzinfo=zone)
        except ValueError:
            missing = True
            continue
        spans.append((_utc(rise), _utc(fall)))
    if missing and (up := _sun_up(observer, start, end)):
        spans.append(up)

    def overlap(span: tuple[datetime, datetime]) -> timedelta:
        return min(span[1], end) - max(span[0], start)

    best = max(spans, key=overlap, default=None)
    if best is None or overlap(best) <= timedelta():
        noon = _utc(datetime.combine(day, time(12), zone))
        return Daylight(day, noon, noon, zone)
    return Daylight(day, *best, zone)


def _sun_up(
    observer: Observer, start: datetime, end: datetime
) -> tuple[datetime, datetime] | None:
    """Return the longest time the sun is seen up between two times, if any.

    The first and last looks that find it up stand for sunrise and sunset,
    so they're a little late and early.
    """
    best = None
    first = None
    when = start
    while when <= end:
        if elevation(observer, when) > 0:
            if first is None:
                first = when
            if best is None or when - first > best[1] - best[0]:
                best = (first, when)
        else:
            first = None
        when += SUN_STEP
    return best


def _utc(when: datetime) -> datetime:
    """Return a time in UTC, rounded to the minute."""
    rounded = when + timedelta(seconds=30)
    return rounded.replace(second=0, microsecond=0).astimezone(UTC)


def build(
    *,
    forecast: Forecast,
    days: Sequence[Daylight],
    marine: Marine | None = None,
    tides: Tides | None = None,
    currents: Currents | None = None,
    model_currents: bool = False,
    alerts: Sequence[Alert] = (),
    spread: Spread | None = None,
) -> list[Hour]:
    """Return the hours of the given local days, from every source.

    Only values that are numbers count. Hours with no wind from any model,
    or no wind direction, are left out. An official warning covers the hours
    from its onset until it stops counting, which for a Special Marine Warning
    is 30 minutes after it ends. Currents come from a station's `currents`,
    or with `model_currents` from the ocean model in `marine`.
    """
    if not days:
        return []
    zone = days[0].zone
    start = datetime.combine(days[0].date, time(), zone)
    end = datetime.combine(days[-1].date + timedelta(days=1), time(), zone)
    by_date = {day.date: day for day in days}
    marine_index = {when: i for i, when in enumerate(marine.times)} if marine else {}
    spreads = dict(zip(spread.times, spread.values, strict=True)) if spread else {}
    tide_heights = dict(tides.hourly) if tides else {}
    hours = []
    for index, when in enumerate(forecast.times):
        if not start <= when < end:
            continue
        winds = tuple(_number(wind) for wind in forecast.at("wind_speed_10m", index))
        wind = _middle(winds)
        direction = mean_direction(forecast.at("wind_direction_10m", index))
        if wind is None or direction is None:
            continue
        local = when.astimezone(zone)
        sun_day = by_date.get(local.date())
        hour: dict[str, Any] = {
            "start": when,
            "daylight": bool(sun_day and sun_day.covers(when)),
            "wind": wind,
            "gust": _middle(forecast.at("wind_gusts_10m", index)) or wind,
            "wind_direction": direction,
            "wind_models": winds,
            "temperature": _middle(forecast.at("temperature_2m", index)),
            "rain_chance": _most(forecast.at("precipitation_probability", index)),
            "visibility": _least(forecast.at("visibility", index)),
            "cape": _most(forecast.at("cape", index)),
            "alerts": tuple(
                alert
                for alert in alerts
                if alert.start < when + HOUR
                and warning_until(alert.event, alert.end) > when
            ),
        }
        if (code := _most(forecast.at("weather_code", index))) is not None:
            hour["weather_code"] = int(code)
        if (sigma := _number(spreads.get(when))) is not None:
            hour["wind_spread"] = sigma
        marine_hour = marine_index.get(when)
        if marine and marine_hour is not None:
            hour.update(
                {
                    field: _number(marine.values[variable][marine_hour])
                    for field, variable in (
                        ("wave_height", "wave_height"),
                        ("wave_period", "wave_period"),
                        ("wave_direction", "wave_direction"),
                        ("water_temperature", "sea_surface_temperature"),
                    )
                }
            )
        if tides:
            hour.update(_tide(tides, tide_heights, when))
        if currents:
            hour.update(_current(currents, when))
        elif model_currents and marine and marine_hour is not None:
            hour.update(_model_current(marine, marine_hour))
        hours.append(Hour(**hour))
    return hours


def localize(
    hours: Sequence[Hour],
    *,
    now: datetime,
    forecast: Forecast | None = None,
    marine: Marine | None = None,
    observations: Sequence[Observation] = (),
    open_water: bool = True,
    exposed: Collection[str] | None = None,
    fetch: Callable[[float], float] | None = None,
    strike: Strike | None = None,
) -> tuple[list[Hour], tuple[Adjustment, ...]]:
    """Apply a spot's local corrections, and say how readings moved it.

    Readings nudge the next hours first, since they're read over the ground
    as the forecast is. The current then makes it the wind on the water, and
    the waves follow that wind, though never to less than three quarters of
    the waves the forecast wind would raise. `forecast` and `marine` are the
    spot's own, for its sensors. `strike` is the nearest lightning a sensor
    at the spot reports, if any (see nowcast.lightning).
    """
    rows = [
        {item.name: getattr(hour, item.name) for item in fields(Hour)} for hour in hours
    ]
    forecast_wind = [(row["wind"], row["wind_direction"]) for row in rows]
    adjustments = nudge(
        rows, latest(observations, now), forecast=forecast, marine=marine, now=now
    )
    for row in rows:
        on_water(row)
    lightning(rows, strike, now)
    shelter(
        rows,
        open_water=open_water,
        exposed=exposed,
        fetch=fetch,
        forecast_wind=forecast_wind,
    )
    return [Hour(**row) for row in rows], adjustments


def on_water(row: dict[str, Any]) -> None:
    """Turn an hour's wind over the ground into the wind on its moving water.

    A boat sails on the water, so it feels the wind less the current: wind
    against the current is stronger on board, and wind with it lighter.
    Gusts and each model's wind come from the same direction as the wind.
    The wind and gusts over the ground are kept. An hour without a known
    current is left as it is.
    """
    current, toward = row.get("current"), row.get("current_direction")
    if current is None or toward is None:
        return
    speed = abs(current)
    direction = row["wind_direction"]
    wind, felt = relative_wind(row["wind"], direction, speed, toward)
    gust, _ = relative_wind(row["gust"], direction, speed, toward)
    row["ground_wind"], row["ground_gust"] = row["wind"], row["gust"]
    row["wind"], row["gust"], row["wind_direction"] = wind, max(gust, wind), felt
    row["wind_models"] = tuple(
        None if model is None else relative_wind(model, direction, speed, toward)[0]
        for model in row.get("wind_models", ())
    )


def _tide(
    tides: Tides, heights: dict[datetime, float], when: datetime
) -> dict[str, float | bool | None]:
    """Return the tide's height and whether it's rising at a time."""
    pair = _around(tides.events, when, lambda event: event.time)
    if pair is None:
        return {"tide_height": heights.get(when)}
    before, after = pair
    height = heights.get(when)
    if height is None:
        height = _cosine(before.time, before.height, after.time, after.height, when)
    return {"tide_height": height, "tide_rising": after.high}


def _current(currents: Currents, when: datetime) -> dict[str, float | str | None]:
    """Return the current's speed and direction at a time, between its events."""
    pair = _around(currents.events, when, lambda event: event.time)
    if pair is None:
        return {}
    before, after = pair
    speed = _cosine(before.time, before.speed, after.time, after.speed, when)
    if not math.isfinite(speed):
        return {}
    direction = currents.flood_direction if speed >= 0 else currents.ebb_direction
    return {"current": speed, "current_direction": direction, "current_source": "noaa"}


def _model_current(marine: Marine, index: int) -> dict[str, float | str]:
    """Return the ocean model's current at the pin for an hour, if it has one."""
    speeds = marine.values.get("ocean_current_velocity")
    directions = marine.values.get("ocean_current_direction")
    if not speeds or not directions:
        return {}
    speed, toward = _number(speeds[index]), _number(directions[index])
    if speed is None or toward is None:
        return {}
    return {"current": speed, "current_direction": toward, "current_source": "model"}


def _around[T](
    events: Sequence[T], when: datetime, key: Callable[[T], datetime]
) -> tuple[T, T] | None:
    """Return the events just before (or at) and just after a time."""
    times = [key(event) for event in events]
    index = bisect_right(times, when)
    if index == 0 or index == len(events):
        return None
    return events[index - 1], events[index]


def _cosine(
    start: datetime, start_value: float, end: datetime, end_value: float, when: datetime
) -> float:
    """Interpolate between two turning points along half a cosine wave."""
    fraction = (when - start) / (end - start)
    return (
        start_value + (end_value - start_value) * (1 - math.cos(math.pi * fraction)) / 2
    )


def _number(value: float | None) -> float | None:
    """Return a value that's a number, or None for a missing, NaN or endless one."""
    return value if value is not None and math.isfinite(value) else None


def _known(values: Sequence[float | None]) -> list[float]:
    return [value for value in values if value is not None and math.isfinite(value)]


def _middle(values: Sequence[float | None]) -> float | None:
    known = _known(values)
    return statistics.median(known) if known else None


def _most(values: Sequence[float | None]) -> float | None:
    known = _known(values)
    return max(known) if known else None


def _least(values: Sequence[float | None]) -> float | None:
    known = _known(values)
    return min(known) if known else None
