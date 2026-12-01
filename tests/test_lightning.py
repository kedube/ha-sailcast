"""Tests for lightning from your own lightning sensor."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.sailcast import ai, profiles
from custom_components.sailcast.const import DOMAIN, NAME
from custom_components.sailcast.coordinator import SAVE_DELAY, SAVED_KEY, Saved
from custom_components.sailcast.diagnostics import async_get_config_entry_diagnostics
from custom_components.sailcast.lightning import CLEAR_DELAY, SETTLE, Strikes, strike
from custom_components.sailcast.limits import LIGHTNING_CLEAR, Level
from custom_components.sailcast.nowcast import Strike
from custom_components.sailcast.rating import Rating
from custom_components.sailcast.repairs import async_update_issues
from custom_components.sailcast.timeline import Hour

from .conftest import HARBOR, KEELBOAT, RECORDED, SAILOR, mock_sources, set_up

SENSOR = "sensor.harbor_lightning_distance"
KM = {"unit_of_measurement": "km"}


@pytest.fixture
async def stormy(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> MockConfigEntry:
    """Return an entry whose harbor has a lightning sensor, set up at RECORDED.

    The sensor has been unknown for an hour, as Blitzortung's is before its
    first strike.
    """
    freezer.move_to(RECORDED - timedelta(hours=1))
    hass.states.async_set(SENSOR, "unknown", KM)
    mock_sources(aioclient_mock)
    harbor = HARBOR | {"data": HARBOR["data"] | {"sensors": {"lightning": SENSOR}}}
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, data={}, subentries_data=[harbor, KEELBOAT, SAILOR]
    )
    entry.add_to_hass(hass)
    await set_up(hass, entry, freezer)
    return entry


async def _settle(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the results be worked out, and move past the refresh's cooldown."""
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _report(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    state: str,
    attributes: dict[str, Any] = KM,
) -> None:
    """Have the sensor report a state, as its integration would."""
    hass.states.async_set(SENSOR, state, attributes)
    await _settle(hass, freezer)


async def _move_to(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, when: datetime
) -> None:
    """Move the clock on, and run what's due by then."""
    freezer.move_to(when)
    async_fire_time_changed(hass)
    await _settle(hass, freezer)


def _hour_now(entry: MockConfigEntry) -> tuple[Hour, Rating]:
    """Return the harbor's hour under way, and its rating for the sailor's boat."""
    results = entry.runtime_data.results.data
    conditions = results.conditions["spot_harbor"]
    index = conditions.index_at(dt_util.utcnow())
    outlook = results.outlook("sailor_alex", "spot_harbor")
    assert index is not None
    assert outlook
    return conditions.hours[index], outlook.boats[0].hours[index].rating


def _struck(entry: MockConfigEntry) -> list[int]:
    """Return the UTC hours lightning makes dangerous at the harbor."""
    conditions = entry.runtime_data.results.data.conditions["spot_harbor"]
    return [hour.start.hour for hour in conditions.hours if hour.lightning is not None]


async def test_close_strike_makes_the_hour_dangerous(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Blitzortung's first strike, 8 km away, makes the hour dangerous at once.

    The hours until 30 minutes after it are dangerous, and the sensor isn't
    one of the spot's readings.
    """
    await _report(hass, freezer, "8")
    hour, rating = _hour_now(stormy)
    assert hour.lightning == 8.0
    assert rating.level is Level.DANGEROUS
    assert rating.reasons[0].key == "lightning"
    assert rating.reasons[0].values == {"distance": 8.0}
    # The strike was at 22:36 UTC, so the danger reaches into the next hour.
    assert _struck(stormy) == [22, 23]
    conditions = stormy.runtime_data.results.data.conditions["spot_harbor"]
    assert conditions.observations == ()


async def test_far_strike_isnt_kept(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A strike 25 km away, beyond 10 miles, changes nothing."""
    await _report(hass, freezer, "25")
    assert stormy.runtime_data.saved.strikes.by_spot == {}
    await stormy.runtime_data.results.async_refresh()
    hour, rating = _hour_now(stormy)
    assert hour.lightning is None
    assert "lightning" not in {reason.key for reason in rating.reasons}


async def test_only_a_change_is_a_strike(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A distance that appears, or comes back from unavailable, isn't a strike.

    Each may be an old strike shown again, as after a restart.
    """
    hass.states.async_remove(SENSOR)
    await _settle(hass, freezer)
    await _report(hass, freezer, "8")
    await _report(hass, freezer, "unavailable")
    await _report(hass, freezer, "6")
    assert stormy.runtime_data.saved.strikes.by_spot == {}
    await stormy.runtime_data.results.async_refresh()
    assert _struck(stormy) == []
    # A new distance from there is one.
    await _report(hass, freezer, "3")
    assert _hour_now(stormy)[0].lightning == 3.0


async def test_sensor_in_miles(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A distance in miles is converted to km."""
    await _report(hass, freezer, "5", {"unit_of_measurement": "mi"})
    assert _hour_now(stormy)[0].lightning == pytest.approx(8.047, abs=0.001)


async def test_farther_strike_doesnt_replace_a_close_one(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A strike beyond 10 miles leaves the close one; a later close one replaces it."""
    await _report(hass, freezer, "8")
    first = stormy.runtime_data.saved.strikes.by_spot["spot_harbor"]
    freezer.tick(timedelta(minutes=5))
    await _report(hass, freezer, "25")
    assert stormy.runtime_data.saved.strikes.by_spot["spot_harbor"] == first
    assert _hour_now(stormy)[0].lightning == 8.0
    freezer.tick(timedelta(minutes=30))
    await _report(hass, freezer, "12")
    later = stormy.runtime_data.saved.strikes.by_spot["spot_harbor"]
    assert later.distance == 12.0
    assert later.time > first.time + LIGHTNING_CLEAR
    hour, rating = _hour_now(stormy)
    assert hour.lightning == 12.0
    assert rating.level is Level.DANGEROUS


async def test_danger_ends_half_an_hour_after_the_strike(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """The results are worked out again just after the half hour, not at the hour.

    The new hour starts while the strike still counts, so it's dangerous
    until the refresh SailCast sets for the end of the half hour.
    """
    await _report(hass, freezer, "8")
    struck = stormy.runtime_data.saved.strikes.by_spot["spot_harbor"].time
    await _move_to(hass, freezer, RECORDED.replace(hour=23, minute=0, second=10))
    hour, rating = _hour_now(stormy)
    assert hour.lightning == 8.0
    assert rating.level is Level.DANGEROUS
    await _move_to(hass, freezer, struck + LIGHTNING_CLEAR - timedelta(seconds=30))
    assert stormy.runtime_data.saved.strikes.by_spot
    await _move_to(hass, freezer, struck + LIGHTNING_CLEAR + CLEAR_DELAY)
    assert stormy.runtime_data.saved.strikes.by_spot == {}
    assert _struck(stormy) == []
    assert "lightning" not in {reason.key for reason in _hour_now(stormy)[1].reasons}


async def test_strike_outlasts_a_reload(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A settings change reloads SailCast; the strike and its end stay."""
    await _report(hass, freezer, "8")
    struck = stormy.runtime_data.saved.strikes.by_spot["spot_harbor"].time
    await hass.config_entries.async_reload(stormy.entry_id)
    await _settle(hass, freezer)
    assert _hour_now(stormy)[0].lightning == 8.0
    # The refresh at its end was set again, after the one at the hour.
    await _move_to(hass, freezer, struck + LIGHTNING_CLEAR - timedelta(seconds=30))
    assert _hour_now(stormy)[0].lightning == 8.0
    await _move_to(hass, freezer, struck + LIGHTNING_CLEAR + CLEAR_DELAY)
    assert stormy.runtime_data.saved.strikes.by_spot == {}
    assert _struck(stormy) == []
    # The watch was set up again: a new strike counts.
    await _report(hass, freezer, "4")
    assert _hour_now(stormy)[0].lightning == 4.0


async def test_unload_stops_watching(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Turning SailCast off stops the watch and the refresh due at the strike's end."""
    await _report(hass, freezer, "8")
    strikes = stormy.runtime_data.saved.strikes
    struck = strikes.by_spot["spot_harbor"].time
    assert await hass.config_entries.async_unload(stormy.entry_id)
    await _report(hass, freezer, "3")
    assert strikes.by_spot["spot_harbor"].distance == 8.0
    await _move_to(hass, freezer, struck + LIGHTNING_CLEAR + CLEAR_DELAY)
    # Nothing forgot it, since nothing was due.
    assert strikes.by_spot["spot_harbor"].distance == 8.0


async def test_strikes_saved_and_read_back(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """A strike is saved for a restart within its half hour, and not after."""
    freezer.move_to(RECORDED)
    saved = Saved(hass)
    await saved.async_load()
    close = Strike(8.0, RECORDED)
    assert saved.strikes.add("spot_harbor", close)
    freezer.tick(timedelta(seconds=SAVE_DELAY + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass_storage[SAVED_KEY]["data"]["strikes"] == {
        "spot_harbor": {"distance": 8.0, "time": RECORDED.isoformat()}
    }
    again = Saved(hass)
    await again.async_load()
    assert again.strikes.get("spot_harbor", dt_util.utcnow()) == close
    later = RECORDED + LIGHTNING_CLEAR
    assert again.strikes.get("spot_harbor", later) is None
    assert again.strikes.as_data(later) == {}


def test_strike_from_a_change() -> None:
    """Only a change from an available state to a distance is a strike."""
    when = RECORDED
    unknown = State(SENSOR, "unknown", KM, last_changed=when - SETTLE)

    def new(value: str, unit: str | None = "km") -> State:
        attributes = {"unit_of_measurement": unit} if unit else {}
        return State(SENSOR, value, attributes, last_updated=when)

    assert strike(unknown, new("8")) == Strike(8.0, when)
    assert strike(State(SENSOR, "12", KM), new("8")) == Strike(8.0, when)
    # Without a unit, km; in miles or meters, converted.
    assert strike(unknown, new("8", None)) == Strike(8.0, when)
    assert strike(unknown, new("1500", "m")) == Strike(1.5, when)
    for not_one in (
        strike(None, new("8")),
        strike(State(SENSOR, "unavailable"), new("8")),
        strike(unknown, None),
        strike(unknown, new("unknown")),
        strike(unknown, new("nan")),
        strike(unknown, new("-1")),
        strike(unknown, new("8", "furlongs")),
        # Unknown only for a moment: an integration starting up, showing the
        # last strike it saw, as a Tempest's or an Ecowitt station's can.
        strike(
            State(SENSOR, "unknown", KM, last_changed=when - timedelta(seconds=20)),
            new("8"),
        ),
    ):
        assert not_one is None


def test_strikes_keep_the_latest_close_one() -> None:
    """Each spot keeps its latest strike within 10 miles, for half an hour."""
    changes: list[None] = []
    strikes = Strikes(on_change=lambda: changes.append(None))
    close = Strike(8.0, RECORDED)
    assert not strikes.add("spot_harbor", Strike(16.2, RECORDED))
    assert strikes.add("spot_harbor", close)
    assert not strikes.add("spot_harbor", Strike(3.0, RECORDED - timedelta(minutes=1)))
    assert strikes.get("spot_harbor", RECORDED) == close
    assert len(changes) == 1
    strikes.forget_old(RECORDED + LIGHTNING_CLEAR - timedelta(seconds=1))
    assert strikes.by_spot == {"spot_harbor": close}
    strikes.forget_old(RECORDED + LIGHTNING_CLEAR)
    assert strikes.by_spot == {}
    assert len(changes) == 2


def test_lightning_sensor_must_be_a_sensor() -> None:
    """The lightning sensor is checked like the others."""
    spot = {"radius": 10_000.0}
    assert profiles.check_spot(spot | {"sensors": {"lightning": "sensor.a"}}) == {}
    assert profiles.check_spot(
        spot | {"sensors": {"lightning": "binary_sensor.lightning"}}
    ) == {"sensors": "invalid_sensor"}


async def test_quiet_lightning_sensor_isnt_an_issue(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A lightning sensor is quiet until there's lightning, so it raises no issue."""
    later = RECORDED + timedelta(hours=13)
    freezer.move_to(later)
    async_update_issues(hass, stormy.runtime_data, later)
    assert not ir.async_get(hass).async_get_issue(DOMAIN, f"quiet_sensor_{SENSOR}")


async def test_diagnostics_show_the_strike(
    hass: HomeAssistant, stormy: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Diagnostics show when the last strike was and how far away, not the sensor."""
    await _report(hass, freezer, "8")
    struck = stormy.runtime_data.saved.strikes.by_spot["spot_harbor"].time
    diagnostics = await async_get_config_entry_diagnostics(hass, stormy)
    assert SENSOR not in json.dumps(diagnostics)
    assert diagnostics["results"]["spots"][0]["lightning"] == {
        "time": struck.isoformat(),
        "distance_km": 8.0,
    }


async def test_ai_gets_the_distance_in_the_readers_units(hass: HomeAssistant) -> None:
    """The briefing and Assist say how far away lightning struck in miles or km."""
    reason = {"key": "lightning", "values": {"distance": 16.09344}}
    hass.config.units = US_CUSTOMARY_SYSTEM
    us = ai.Units(hass)
    assert us.reason(reason) == {"reason": "lightning", "distance": 10.0}
    assert us.names["distance"] == "miles"
    hass.config.units = METRIC_SYSTEM
    metric = ai.Units(hass)
    assert metric.reason(reason) == {"reason": "lightning", "distance": 16.1}
    assert metric.names["distance"] == "km"
