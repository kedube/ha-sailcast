"""Summaries of conditions over a stretch of hours.

The panel shows them under each day and for each window, the advice is built
from them, and calendar events describe a window with them. Values are in the
timeline's units: knots for wind and current, meters and °C for the rest.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import statistics
from typing import TYPE_CHECKING, Final

from .geo import angle_between, mean_direction
from .limits import AGAINST_CURRENT_MIN_PERIOD, AGAINST_CURRENT_MODIFIER
from .timeline import HOUR, Hour

if TYPE_CHECKING:
    from .providers.noaa_coops import CurrentEvent

# The wind is building or easing when the last third of the hours averages
# this much (kt) more or less than the first third.
TREND_CHANGE: Final = 2.0
# Wind against current that's worth a mention: current of this much (kt), or
# less where the rating already counts it, in short waves, under wind of at
# least this much (kt), blowing within 60 degrees of straight against it.
AGAINST_CURRENT: Final = 0.8
AGAINST_CURRENT_WIND: Final = 10.0
AGAINST_CURRENT_ANGLE: Final = 120.0
# A station's current turns at a slack water: an event weaker than this (kt).
SLACK: Final = 0.1


class Trend(StrEnum):
    """Which way the wind goes over the hours."""

    BUILDING = "building"
    EASING = "easing"


@dataclass(frozen=True, slots=True, kw_only=True)
class Summary:
    """Conditions over some hours: ranges, the most rain and the worst weather.

    Ranges are (lowest, highest). Waves and temperatures are None when no
    hour has them.
    """

    hours: int
    wind_low: float
    wind_high: float
    gust: float
    direction: float
    trend: Trend | None
    waves: tuple[float, float] | None
    temperature: tuple[float, float] | None
    rain_chance: float | None
    weather_code: int | None
    visibility: float | None
    water_temperature: float | None


def summarize(hours: Sequence[Hour]) -> Summary | None:
    """Return a summary of the hours, or None if there are none.

    Every hour has a wind direction, since the timeline leaves out hours
    without one, so their average is known whenever there are hours.
    """
    if not hours:
        return None
    if (direction := mean_direction([hour.wind_direction for hour in hours])) is None:
        return None
    winds = [hour.wind for hour in hours]
    third = max(1, len(hours) // 3)
    early = statistics.fmean(winds[:third])
    late = statistics.fmean(winds[-third:])
    trend = None
    if late - early >= TREND_CHANGE:
        trend = Trend.BUILDING
    elif early - late >= TREND_CHANGE:
        trend = Trend.EASING
    return Summary(
        hours=len(hours),
        wind_low=min(winds),
        wind_high=max(winds),
        gust=max(hour.gust for hour in hours),
        direction=direction,
        trend=trend,
        waves=_range([hour.wave_height for hour in hours]),
        temperature=_range([hour.temperature for hour in hours]),
        rain_chance=_most([hour.rain_chance for hour in hours]),
        weather_code=_most_code([hour.weather_code for hour in hours]),
        visibility=_least([hour.visibility for hour in hours]),
        water_temperature=next(
            (
                hour.water_temperature
                for hour in hours
                if hour.water_temperature is not None
            ),
            None,
        ),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class CurrentSummary:
    """The current over some hours, at its strongest.

    `source` is the hours' current source, "noaa" or "model". `flow` is
    "flood" or "ebb" at the strongest hour, or "current" for the ocean
    model, which knows no flood or ebb. `strongest` is its speed (kt) and
    `direction` where the water then flows to. `turns` are a station's slack
    waters in the hours, and `against` says whether the wind blows hard
    against a strong current in any of them (see `against_current`).
    """

    source: str
    flow: str
    strongest: float
    direction: float | None
    turns: tuple[datetime, ...]
    against: bool


def summarize_current(
    hours: Sequence[Hour],
    events: Sequence[CurrentEvent],
    start: datetime,
    end: datetime,
) -> CurrentSummary | None:
    """Return the current from `start` to `end`, or None if it isn't known.

    `hours` are the ones in that time, and `events` the station's slack and
    peak times.
    """
    known = [hour for hour in hours if hour.current is not None]
    if not known:
        return None
    peak = max(known, key=lambda hour: abs(hour.current or 0))
    return CurrentSummary(
        source=peak.current_source or "noaa",
        flow=flow(peak),
        strongest=abs(peak.current or 0),
        direction=peak.current_direction,
        turns=tuple(
            event.time
            for event in events
            if start <= event.time <= end and abs(event.speed) < SLACK
        ),
        against=any(against_current(hour) for hour in known),
    )


def flow(hour: Hour) -> str:
    """Return whether the current is on the flood or the ebb.

    The ocean model's has neither, so it's just "current".
    """
    if hour.current_source == "model":
        return "current"
    return "flood" if (hour.current or 0) > 0 else "ebb"


def against_current(hour: Hour) -> bool:
    """Return whether the wind blows hard against a strong current."""
    if hour.current is None or hour.current_direction is None:
        return False
    downwind = (hour.wind_direction + 180) % 360
    # The rating's own threshold, which is lower in short waves.
    period = max(AGAINST_CURRENT_MIN_PERIOD, hour.wave_period or 0)
    rated = AGAINST_CURRENT_MODIFIER * period
    return (
        abs(hour.current) >= min(AGAINST_CURRENT, rated)
        and hour.wind >= AGAINST_CURRENT_WIND
        and angle_between(downwind, hour.current_direction) >= AGAINST_CURRENT_ANGLE
    )


def hours_between(hours: Sequence[Hour], start: datetime, end: datetime) -> list[Hour]:
    """Return the hours that overlap a stretch of time."""
    return [hour for hour in hours if hour.start < end and hour.start + HOUR > start]


def _range(values: Sequence[float | None]) -> tuple[float, float] | None:
    known = [value for value in values if value is not None]
    return (min(known), max(known)) if known else None


def _most(values: Sequence[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return max(known) if known else None


def _most_code(values: Sequence[int | None]) -> int | None:
    known = [value for value in values if value is not None]
    return max(known) if known else None


def _least(values: Sequence[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return min(known) if known else None
