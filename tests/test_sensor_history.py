"""Tests for your sensors' past readings, read from the recorder."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import Recorder, history, statistics
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.typing import RecorderInstanceContextManager
from sqlalchemy.exc import OperationalError

from custom_components.sailcast.providers import ProviderError, ha_entity

from .conftest import RECORDED


@pytest.fixture(autouse=True)
def mock_recorder_before_hass(
    async_test_recorder: RecorderInstanceContextManager,
) -> None:
    """Get the recorder ready before Home Assistant starts."""


async def test_sensor_history(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Your sensors' past wind comes from the recorder, in 10-minute steps.

    Each step has the mean wind, the highest gust and the last direction, in
    knots and degrees. Other fields have none, and nor does a sensor that
    isn't a number.
    """
    start = RECORDED - timedelta(hours=1)
    for minutes, wind, gust, direction in (
        (0, "5", "8", "250"),
        (4, "6", "9", "260"),
        (12, "4", "7", "270"),
        (14, "nan", "unavailable", "275"),
    ):
        freezer.move_to(start + timedelta(minutes=minutes))
        for entity, value in (
            ("sensor.wind", wind),
            ("sensor.gust", gust),
            ("sensor.direction", direction),
            ("sensor.air", "18"),
        ):
            hass.states.async_set(entity, value, {"unit_of_measurement": "m/s"})
        await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    freezer.move_to(RECORDED)
    sensors = {
        "wind": "sensor.wind",
        "gust": "sensor.gust",
        "wind_direction": "sensor.direction",
        "temperature": "sensor.air",
    }
    found = await ha_entity.async_history(hass, sensors, RECORDED)
    assert set(found) == {"wind", "gust", "wind_direction"}
    assert [round(reading.value, 2) for reading in found["wind"]] == [10.69, 7.78]
    assert [round(reading.value, 2) for reading in found["gust"]] == [17.49, 13.61]
    assert [reading.value for reading in found["wind_direction"]] == [260, 275]
    assert found["wind"][0].time == start + timedelta(minutes=4)


async def test_sensor_history_without_the_recorder(hass: HomeAssistant) -> None:
    """Without the recorder, your sensors have no past readings."""
    assert await ha_entity.async_history(hass, {"wind": "sensor.wind"}, RECORDED) == {}


async def test_hourly_wind(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A wind sensor's hourly means come from the recorder's statistics, in knots.

    Each hour on the clock is the mean of the hour before it and the hour
    after, as forecasts give the wind at the hour.
    """
    freezer.move_to(RECORDED)
    start = RECORDED.replace(minute=0) - timedelta(hours=4)
    async_import_statistics(
        hass,
        {
            "mean_type": StatisticMeanType.ARITHMETIC,
            "has_sum": False,
            "name": "Dock wind",
            "source": "recorder",
            "statistic_id": "sensor.dock_wind",
            "unit_class": "speed",
            "unit_of_measurement": "m/s",
        },
        [
            {
                "start": start + timedelta(hours=hours),
                "mean": mean,
                "min": mean,
                "max": mean,
            }
            for hours, mean in ((0, 4.0), (1, 6.0), (2, 5.0), (3, float("nan")))
        ],
    )
    await async_wait_recording_done(hass)
    found = await ha_entity.async_hourly_wind(hass, "sensor.dock_wind", start, RECORDED)
    assert found == {
        start + timedelta(hours=1): pytest.approx(5.0 * 1.943844, abs=0.001),
        start + timedelta(hours=2): pytest.approx(5.5 * 1.943844, abs=0.001),
    }
    assert (
        await ha_entity.async_hourly_wind(hass, "sensor.unknown", start, RECORDED) == {}
    )


async def test_database_errors(
    recorder_mock: Recorder, hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database that can't be read leaves no readings, not a failed forecast."""

    def broken(*_: object, **__: object) -> None:
        raise OperationalError("SELECT", {}, Exception("server has gone away"))

    monkeypatch.setattr(history, "get_significant_states", broken)
    monkeypatch.setattr(statistics, "statistics_during_period", broken)
    sensors = {"wind": "sensor.dock_wind"}
    assert await ha_entity.async_history(hass, sensors, RECORDED) == {}
    with pytest.raises(ProviderError):
        await ha_entity.async_hourly_wind(
            hass, "sensor.dock_wind", RECORDED - timedelta(days=1), RECORDED
        )
