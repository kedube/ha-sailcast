"""The week the panel shows for a sailor in one boat at one spot.

Today's earlier hours keep their conditions for the charts, with the wind
measured in the hours before and how it's set to change next, but a day's
windows, score and ratings count only the hours still to come that the boat
can sail in, as the panel shows them: its daylight hours, or every hour with
navigation lights. Values are in the timeline's units (knots, meters and °C)
and times in UTC; the panel converts them to the user's units and time zone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
import math
from typing import Any, Final

from .advice import advise
from .nowcast import FIELDS, Observation, latest
from .outlook import (
    BoatOutlook,
    HourOutlook,
    Outlook,
    SpotConditions,
    day_windows,
    sails,
)
from .profiles import SizeClass
from .providers import HISTORY
from .providers.noaa_coops import CurrentEvent
from .rating import Rating
from .scoring import Slot, Window, best_window, confidence, day_score, steady_level
from .summary import (
    CurrentSummary,
    Summary,
    against_current,
    hours_between,
    summarize,
    summarize_current,
)
from .timeline import HOUR, Hour

# How far ahead the wind's trend looks.
TREND_HOURS: Final = 6


def week(
    outlook: Outlook, boat: BoatOutlook, conditions: SpotConditions, now: datetime
) -> dict[str, Any]:
    """Return a sailor's week in a boat at a spot, for the panel."""
    zone = conditions.days[0].zone if conditions.days else None
    hours = conditions.hours
    text = conditions.marine_text
    days = []
    for day in conditions.days:
        indexes = [
            index
            for index, hour in enumerate(hours)
            if hour.start.astimezone(zone).date() == day.date
        ]
        ahead = [
            index
            for index in indexes
            if sails(boat.boat, hours[index]) and hours[index].start + HOUR > now
        ]
        slots = [
            Slot(hours[index].start, score, boat.hours[index].available)
            for index in ahead
            if (score := boat.hours[index].score) is not None
        ]
        windows = day_windows(boat.boat, slots, day)
        best = best_window(windows)
        agreement = confidence([hours[index] for index in ahead])
        summary = summarize([hours[index] for index in ahead])
        sailor_hours = outlook.hours_on(day.date)
        days.append(
            {
                "date": day.date.isoformat(),
                "sunrise": day.sunrise.isoformat(),
                "sunset": day.sunset.isoformat(),
                "over": not ahead,
                "available": any(boat.hours[index].available for index in ahead),
                # The sailor's stretches of hours that day, None if they
                # don't sail, and whether they were set for this date.
                "hours": None
                if sailor_hours is None
                else [asdict(item) for item in sailor_hours],
                "changed": day.date in outlook.changes,
                "score": day_score(slots, windows),
                "confidence": agreement[0] if agreement else None,
                "spread": agreement[1] if agreement else None,
                "windows": [
                    _window(window, hours, conditions.current_events)
                    for window in windows
                ],
                "best": windows.index(best) if best else None,
                "sizes": {
                    size.value: _size(
                        [outlook.sizes[size][index] for index in ahead],
                        [hours[index] for index in ahead],
                    )
                    for size in SizeClass
                    if ahead
                },
                "summary": _summary(summary),
                "tides": [
                    {
                        "time": event.time.isoformat(),
                        "height": event.height,
                        "high": event.high,
                    }
                    for event in conditions.tide_events
                    if event.time.astimezone(zone).date() == day.date
                ],
                # The forecaster's written forecast for the day, by language.
                "forecast_text": [
                    {"name": dict(period.name), "text": dict(period.text)}
                    for period in (text.on(day.date) if text else ())
                ],
                "advice": [
                    {
                        "key": advice.key,
                        "icon": advice.icon,
                        "values": dict(advice.values),
                        "hot": advice.hot,
                    }
                    for advice in advise(
                        conditions.spot,
                        boat.boat.size_class,
                        outlook.sailor.skill,
                        day,
                        [hours[index] for index in ahead],
                        tides=conditions.tide_events,
                        lights=boat.boat.lights,
                        length=boat.boat.length,
                        draft=boat.boat.draft,
                        water=conditions.water,
                    )
                ],
            }
        )
    first, last = (hours[0].start, hours[-1].start + HOUR) if hours else (now, now)
    return {
        "spot": outlook.spot.id,
        "sailor": outlook.sailor.id,
        "boat": boat.boat.id,
        "lights": boat.boat.lights,
        "now": now.isoformat(),
        "days": days,
        "hours": [
            _hour(
                item,
                {
                    size.value: outlook.sizes[size][index].level.key
                    for size in SizeClass
                },
            )
            for index, item in enumerate(boat.hours)
        ],
        "current_events": [
            {"time": event.time.isoformat(), "speed": event.speed}
            for event in conditions.current_events
            if first - HOUR <= event.time <= last + HOUR
        ],
        "trend": _trend(hours, now),
        "forecast_text_provider": text.provider if text else None,
        "forecast_text_issued": text.issued.isoformat() if text else None,
        "alerts": [
            {
                "event": alert.event,
                "start": alert.start.isoformat(),
                "end": alert.end.isoformat(),
                "headline": alert.headline,
                "issued": alert.issued.isoformat() if alert.issued else None,
                "issuer": alert.issuer,
                "details": alert.details,
            }
            for alert in conditions.alerts
        ],
    }


def _hour(item: HourOutlook, sizes: dict[str, str]) -> dict[str, Any]:
    hour, rating = item.hour, item.rating
    return {
        "time": hour.start.isoformat(),
        "daylight": hour.daylight,
        "available": item.available,
        "wind": hour.wind,
        "gust": hour.gust,
        "direction": _round(hour.wind_direction),
        "models": list(hour.wind_models),
        "temperature": hour.temperature,
        "rain_chance": hour.rain_chance,
        "weather_code": hour.weather_code,
        "visibility": hour.visibility,
        "visibility_measured": hour.visibility_measured,
        "wave_height": hour.wave_height,
        "wave_period": hour.wave_period,
        "wave_source": hour.wave_source,
        "wind_spread": hour.wind_spread,
        "adjusted": list(hour.adjusted),
        "water_temperature": hour.water_temperature,
        "tide_height": hour.tide_height,
        "tide_rising": hour.tide_rising,
        "current": hour.current,
        "current_direction": _round(hour.current_direction),
        "current_source": hour.current_source,
        # Whether the wind blows hard against a strong current (the advice's
        # test), and the wind and gusts over the ground, before the current.
        "against_current": against_current(hour),
        "ground_wind": hour.ground_wind,
        "ground_gust": hour.ground_gust,
        "rating": rating.level.key,
        "reasons": [reason.as_dict() for reason in rating.reasons],
        "score": item.score,
        "sizes": sizes,
        "warnings": [alert.event for alert in hour.alerts],
    }


def readings_now(observations: Sequence[Observation], now: datetime) -> dict[str, Any]:
    """Return each field's freshest reading and every source's newest, for the panel."""
    return {
        "fields": {
            key: {
                "value": reading.value,
                "time": reading.time.isoformat(),
                "kind": observation.kind,
                "station": observation.station,
            }
            # Wind and gusts scaled to 10 m say the height they were read at.
            | ({"from_height": reading.from_height} if reading.from_height else {})
            for key, (observation, reading) in latest(observations, now).items()
        },
        "sources": [
            {
                "kind": observation.kind,
                "station": observation.station,
                "newest": newest.isoformat()
                if (newest := observation.readings.latest)
                else None,
            }
            for observation in observations
        ],
    }


def measured(
    observations: Sequence[Observation], now: datetime
) -> dict[str, Any] | None:
    """Return the wind, gusts and direction measured in the past hours, for the chart.

    They come from one source, the best with wind readings in that time, in
    the order readings nudge the forecast: your sensors, the buoy, then the
    airport. Wind and gusts are at 10 m, as the forecast is.
    """
    for kind in FIELDS["wind"][1]:
        for observation in observations:
            if observation.kind != kind:
                continue
            series = {
                key: [
                    {"time": reading.time.isoformat(), "value": round(reading.value, 1)}
                    for reading in observation.readings.history.get(key, ())
                    if now - HISTORY <= reading.time <= now
                    and math.isfinite(reading.value)
                ]
                for key in ("wind", "gust", "wind_direction")
            }
            if series["wind"]:
                return {"kind": kind, "station": observation.station, **series}
    return None


def _trend(hours: Sequence[Hour], now: datetime) -> dict[str, Any] | None:
    """Return the wind and direction now and TREND_HOURS later, if both are known."""
    index = next(
        (i for i, hour in enumerate(hours) if hour.start <= now < hour.start + HOUR),
        None,
    )
    if index is None or index + TREND_HOURS >= len(hours):
        return None
    first, last = hours[index], hours[index + TREND_HOURS]
    return {
        "hours": TREND_HOURS,
        "wind": [round(first.wind, 1), round(last.wind, 1)],
        "direction": [_round(first.wind_direction), _round(last.wind_direction)],
    }


def _window(
    window: Window, hours: Sequence[Hour], events: Sequence[CurrentEvent]
) -> dict[str, Any]:
    during = hours_between(hours, window.start, window.end)
    summary = summarize(during)
    return {
        "start": window.start.isoformat(),
        "end": window.end.isoformat(),
        "score": window.score,
        "hours": window.hours,
        "wind_low": summary.wind_low if summary else None,
        "wind_high": summary.wind_high if summary else None,
        "gust": summary.gust if summary else None,
        "direction": _round(summary.direction) if summary else None,
        "current": current_dict(
            summarize_current(during, events, window.start, window.end)
        ),
    }


def current_dict(current: CurrentSummary | None) -> dict[str, Any] | None:
    """Return the current over some hours as the panel and the AI take it."""
    if current is None:
        return None
    return {
        "source": current.source,
        "flow": current.flow,
        "strongest": round(current.strongest, 2),
        "direction": _round(current.direction),
        "turns": [turn.isoformat() for turn in current.turns],
        "against": current.against,
    }


def _size(ratings: Sequence[Rating], hours: Sequence[Hour]) -> dict[str, Any]:
    """Return a boat size's day: its steady and worst rating, and why."""
    levels = [rating.level for rating in ratings]
    worst = max(levels)
    at = levels.index(worst)
    return {
        "best": steady_level(levels).key,
        "worst": worst.key,
        "worst_at": hours[at].start.isoformat(),
        "reasons": [item.as_dict() for item in ratings[at].reasons],
    }


def _summary(summary: Summary | None) -> dict[str, Any] | None:
    if summary is None:
        return None
    return {
        "wind_low": summary.wind_low,
        "wind_high": summary.wind_high,
        "gust": summary.gust,
        "direction": _round(summary.direction),
        "trend": summary.trend,
        "waves": list(summary.waves) if summary.waves else None,
        "temperature": list(summary.temperature) if summary.temperature else None,
        "rain_chance": summary.rain_chance,
        "weather_code": summary.weather_code,
        "visibility": summary.visibility,
        "water_temperature": summary.water_temperature,
    }


def _round(direction: float | None) -> int | None:
    """Return a direction to the degree, or None if it isn't known."""
    return None if direction is None else round(direction)
