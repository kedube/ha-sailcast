"""Tests for how each model's day-ahead wind did lately against what was measured."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.sailcast.accuracy import FEWEST_HOURS, Score, compare, hourly
from custom_components.sailcast.const import DOMAIN, NAME
from custom_components.sailcast.coordinator import AccuracyCoordinator, Budget
from custom_components.sailcast.profiles import Profiles
from custom_components.sailcast.providers import Reading, ndbc, open_meteo

from .conftest import HARBOR, KEELBOAT, RECORDED, SAILOR, previous_runs, with_stations

START = datetime(2026, 11, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)


def forecast(*models: list[float | None]) -> open_meteo.Forecast:
    """Return the models' past wind, hour by hour from START."""
    return open_meteo.Forecast(
        times=tuple(START + HOUR * index for index in range(len(models[0]))),
        values={"wind_speed_10m": tuple(tuple(model) for model in models)},
    )


def test_hourly() -> None:
    """Each hour is the mean of the readings within half an hour of it."""
    readings = [
        Reading(10.0, START + timedelta(minutes=minutes)) for minutes in (-30, -10, 10)
    ] + [Reading(16.0, START + timedelta(minutes=29))]
    assert hourly(readings) == {START: 11.5}
    assert hourly([Reading(4.0, START + timedelta(minutes=30))]) == {START + HOUR: 4.0}


def test_compare() -> None:
    """Each model and the median are judged on the same hours.

    An hour one model lacks doesn't count, nor does one not yet measured or
    still to come. A model with nothing here at all is left out.
    """
    hours = FEWEST_HOURS + 3
    measured = {START + HOUR * index: 10.0 for index in range(hours)}
    del measured[START + HOUR * 5]
    ifs = [12.0] * (hours + 1)
    gfs = [9.0] * (hours + 1)
    gfs[7] = None
    icon = [6.0] * (hours + 1)
    now = START + HOUR * (hours - 1)
    found = compare(
        forecast(ifs, gfs, icon, [None] * (hours + 1)),
        measured,
        kind="buoy",
        station="46258",
        now=now,
    )
    assert found is not None
    assert found.hours == hours - 3
    assert (found.start, found.end) == (START, now)
    assert found.median == Score(error=1.0, bias=-1.0)
    assert found.models == {
        "ecmwf_ifs": Score(error=2.0, bias=2.0),
        "ncep_gfs_seamless": Score(error=1.0, bias=-1.0),
        "dwd_icon_seamless": Score(error=4.0, bias=-4.0),
    }
    assert found.as_dict()["median"] == {"error": 1.0, "bias": -1.0}
    assert type(found).from_dict(found.as_dict()) == found
    # Too few hours say too little.
    assert (
        compare(
            forecast(ifs, gfs, icon, [None] * (hours + 1)),
            measured,
            kind="buoy",
            station="46258",
            now=START + HOUR * 40,
        )
        is None
    )
    assert (
        compare(forecast([None] * 3), {START: 1.0}, kind="buoy", station="x", now=now)
        is None
    )


def buoy_file(speed: float) -> str:
    """Return a buoy's whole realtime file: the same wind every 10 minutes."""
    lines = [
        "#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP"
        "  DEWP  VIS PTDY  TIDE",
        "#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC"
        "  degC  nmi  hPa    ft",
    ]
    when = RECORDED.replace(minute=30)
    while when > RECORDED - timedelta(days=16):
        lines.append(
            f"{when:%Y %m %d %H %M} 270 {speed:4.1f}  7.0    MM    MM    MM  MM"
            " 1019.6  21.0  22.8    MM   MM   MM    MM"
        )
        when -= timedelta(minutes=10)
    return "\n".join(lines) + "\n"


@pytest.fixture
def harbor_buoy(hass: HomeAssistant) -> MockConfigEntry:
    """Return an entry with one spot that reads a buoy."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        data={},
        subentries_data=[with_stations(HARBOR, "46258"), KEELBOAT, SAILOR],
    )
    entry.add_to_hass(hass)
    return entry


async def test_worked_out_once_a_day(
    hass: HomeAssistant,
    harbor_buoy: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A spot's accuracy comes from its buoy, at 10 m, once a day, kept on disk."""
    freezer.move_to(RECORDED)
    # 5 m/s at 4 m is 10.6 kt at 10 m.
    aioclient_mock.get(ndbc.REALTIME_URL.format(station="46258"), text=buoy_file(5.0))
    aioclient_mock.get(
        open_meteo.PREVIOUS_URL,
        side_effect=previous_runs(
            {
                "ecmwf_ifs": 11.6,
                "ncep_gfs_seamless": 13.6,
                "dwd_icon_seamless": 8.6,
                "gem_seamless": 10.6,
            }
        ),
    )
    heights: list[str] = []

    async def height(buoy: str) -> float:
        heights.append(buoy)
        return 4.0

    def coordinator() -> AccuracyCoordinator:
        observations: Any = SimpleNamespace(async_height=height)
        return AccuracyCoordinator(
            hass,
            harbor_buoy,
            Profiles.from_entry(harbor_buoy),
            Budget(),
            observations,
        )

    accuracy = coordinator()
    await accuracy.async_refresh()
    found = accuracy.data["spot_harbor"]
    assert (found.kind, found.station) == ("buoy", "46258")
    assert found.hours == 14 * 24
    assert found.end == RECORDED.replace(minute=0) + HOUR
    assert found.models["ecmwf_ifs"].bias == pytest.approx(1.0, abs=0.05)
    assert found.models["ncep_gfs_seamless"].error == pytest.approx(3.0, abs=0.05)
    assert found.models["dwd_icon_seamless"].bias == pytest.approx(-2.0, abs=0.05)
    assert found.models["gem_seamless"].error == pytest.approx(0.0, abs=0.05)
    # The median of four is the mean of the middle two: 10.6 and 11.6.
    assert found.median.bias == pytest.approx(0.5, abs=0.05)
    assert heights == ["46258"]
    assert aioclient_mock.call_count == 2
    # Within the day, and after a restart, it isn't fetched again.
    freezer.tick(timedelta(hours=12))
    await accuracy.async_refresh()
    again = coordinator()
    await again.async_refresh()
    assert again.data["spot_harbor"].as_dict() == found.as_dict()
    assert aioclient_mock.call_count == 2
    freezer.tick(timedelta(hours=12, minutes=1))
    await again.async_refresh()
    assert aioclient_mock.call_count == 4
    assert again.data["spot_harbor"].made == RECORDED + timedelta(days=1, minutes=1)


async def test_not_enough_readings(
    hass: HomeAssistant,
    harbor_buoy: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Without wind readings, a spot has no accuracy, and it's tried once a day."""
    freezer.move_to(RECORDED)
    aioclient_mock.get(
        ndbc.REALTIME_URL.format(station="46258"),
        text=buoy_file(5.0).replace(" 5.0 ", "  MM "),
    )

    async def height(_: str) -> None:
        return None

    accuracy = AccuracyCoordinator(
        hass,
        harbor_buoy,
        Profiles.from_entry(harbor_buoy),
        Budget(),
        SimpleNamespace(async_height=height),  # type: ignore[arg-type]
    )
    await accuracy.async_refresh()
    assert accuracy.data == {}
    await accuracy.async_refresh()
    assert aioclient_mock.call_count == 1
