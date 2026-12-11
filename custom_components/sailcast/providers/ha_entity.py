"""Your own sensors: a weather station or a boat's instruments, as readings.

Each field a spot uses can come from any Home Assistant sensor. Values are
converted from the sensor's unit, and each is timed by when the sensor last
reported, so a sensor that stops reporting expires like a buoy. For the day
chart, the wind, gusts and direction of the past hours come from Home
Assistant's recorder, where it's running, in 10-minute steps.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
import logging
import math
from typing import Any, Final

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.unit_conversion import SpeedConverter, TemperatureConverter

from . import HISTORY, HISTORY_FIELDS, ProviderError, Reading, Readings

LOGGER = logging.getLogger(__package__)

SPEEDS: Final = frozenset({"wind", "gust"})
TEMPERATURES: Final = frozenset({"temperature", "water_temperature"})
DIRECTIONS: Final = frozenset({"wind_direction"})
FIELDS: Final = ("wind", "gust", "wind_direction", "temperature", "water_temperature")
# Past readings are put in steps this long: the mean wind, the highest gust
# and the last direction in each.
STEP: Final = timedelta(minutes=10)


def read(hass: HomeAssistant, sensors: Mapping[str, str]) -> Readings:
    """Return the sensors' latest values, leaving out any that can't be read."""
    fields: dict[str, Reading] = {}
    for key, entity_id in sensors.items():
        state = hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            continue
        try:
            number = float(state.state)
            # "nan" and "inf" read as numbers, but aren't readings.
            if not math.isfinite(number):
                continue
            value = convert(key, number, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
        except HomeAssistantError, ValueError:
            continue
        if value is not None:
            fields[key] = Reading(value, state.last_reported)
    return Readings(fields)


def convert(key: str, value: float, unit: str | None) -> float | None:
    """Return a sensor's value in SailCast's units, or None for an unknown field.

    A sensor without a unit is taken to be in knots or °C already.
    """
    if key in SPEEDS:
        return SpeedConverter.convert(
            value, unit or UnitOfSpeed.KNOTS, UnitOfSpeed.KNOTS
        )
    if key in TEMPERATURES:
        return TemperatureConverter.convert(
            value, unit or UnitOfTemperature.CELSIUS, UnitOfTemperature.CELSIUS
        )
    if key in DIRECTIONS:
        return value % 360
    return None


async def async_history(
    hass: HomeAssistant, sensors: Mapping[str, str], now: datetime
) -> dict[str, tuple[Reading, ...]]:
    """Return the sensors' wind, gusts and direction over the past hours, oldest first.

    They come from the recorder, so there are none without it.
    """
    wanted = {key: entity for key, entity in sensors.items() if key in HISTORY_FIELDS}
    if not wanted or "recorder" not in hass.config.components:
        return {}
    # The recorder is only imported once it's known to be running.
    from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415
    from sqlalchemy.exc import SQLAlchemyError  # noqa: PLC0415

    try:
        found = await get_instance(hass).async_add_executor_job(
            partial(
                history.get_significant_states,
                hass,
                now - HISTORY,
                now,
                sorted(set(wanted.values())),
                include_start_time_state=False,
                significant_changes_only=False,
            )
        )
    except SQLAlchemyError as err:
        # The forecast doesn't need them, so it's shown without.
        LOGGER.debug("Couldn't read your sensors' history: %s", err)
        return {}
    return {
        key: steps
        for key, entity in wanted.items()
        if (steps := _steps(key, found.get(entity, []), now))
    }


def _steps(
    key: str, states: Sequence[State | dict[str, Any]], now: datetime
) -> tuple[Reading, ...]:
    """Return a sensor's past readings, one for each step that has any."""
    steps: dict[int, list[float]] = {}
    times: dict[int, datetime] = {}
    start = now - HISTORY
    for state in states:
        if not isinstance(state, State):
            continue
        try:
            number = float(state.state)
            if not math.isfinite(number):
                continue
            value = convert(key, number, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
        except HomeAssistantError, ValueError:
            continue
        if value is None:
            continue
        step = int((state.last_changed - start) / STEP)
        steps.setdefault(step, []).append(value)
        times[step] = state.last_changed
    readings = []
    for step in sorted(steps):
        values = steps[step]
        if key == "gust":
            value = max(values)
        elif key in DIRECTIONS:
            value = values[-1]
        else:
            value = sum(values) / len(values)
        readings.append(Reading(value, times[step]))
    return tuple(readings)


async def async_hourly_wind(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Return a wind sensor's mean for each hour, in knots, from the recorder.

    The recorder keeps hourly statistics for sensors with a state class, each
    the mean from one hour to the next. Two in a row are averaged for the
    hour between them, the time forecasts give. There are none without the
    recorder, or for a sensor it keeps no statistics for.
    """
    if "recorder" not in hass.config.components:
        return {}
    from homeassistant.components.recorder import get_instance  # noqa: PLC0415
    from homeassistant.components.recorder.statistics import statistics_during_period  # noqa: PLC0415
    from sqlalchemy.exc import SQLAlchemyError  # noqa: PLC0415

    try:
        found = await get_instance(hass).async_add_executor_job(
            partial(
                statistics_during_period,
                hass,
                start - timedelta(hours=1),
                end,
                {entity_id},
                "hour",
                {"speed": UnitOfSpeed.KNOTS},
                {"mean"},
            )
        )
    except SQLAlchemyError as err:
        raise ProviderError(f"Couldn't read {entity_id}'s statistics: {err}") from err
    means = {
        datetime.fromtimestamp(row["start"], UTC): mean
        for row in found.get(entity_id, [])
        if (mean := row.get("mean")) is not None and math.isfinite(mean)
    }
    hour = timedelta(hours=1)
    return {
        when + hour: (value + after) / 2
        for when, value in means.items()
        if (after := means.get(when + hour)) is not None
    }
