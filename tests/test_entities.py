"""Tests for SailCast's entities, devices and how they follow the profiles."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.sailcast.const import DOMAIN
from custom_components.sailcast.providers import nws, open_meteo, openfreemap

from .conftest import RECORDED, mock_sources, set_up


def nws_alert(event: str, start: str, end: str) -> dict[str, object]:
    """Return an NWS alert for the test spots' zone, in effect from start to end."""
    return {
        "properties": {
            "status": "Actual",
            "messageType": "Alert",
            "event": event,
            "onset": start,
            "effective": start,
            "ends": end,
            "expires": end,
            "geocode": {"UGC": ["PZZ740"]},
        }
    }


async def test_devices_and_subentries(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Each spot and sailor is a device, tied to its subentry."""
    harbor = device_registry.async_get_device_by_identifier(
        (DOMAIN, "spot_harbor"), loaded.entry_id
    )
    alex = device_registry.async_get_device_by_identifier(
        (DOMAIN, "sailor_alex"), loaded.entry_id
    )
    assert harbor
    assert harbor.name == "Harbor"
    assert alex
    assert alex.name == "Alex"
    warning = entity_registry.async_get("binary_sensor.harbor_marine_warning")
    rating = entity_registry.async_get("sensor.alex_harbor_rating")
    assert warning
    assert warning.config_subentry_id == "spot_harbor"
    assert rating
    assert rating.device_id == alex.id
    assert rating.config_subentry_id == "sailor_alex"


async def test_conditions_are_off_by_default(
    hass: HomeAssistant, loaded: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    """Spot conditions start disabled; rivers get waves but no water temperature.

    Sheltered water's waves are worked out from its fetch, and water
    temperature comes from the ocean model, for open water only.
    """
    for entity_id in (
        "sensor.harbor_wind",
        "sensor.harbor_wave_height",
        "sensor.river_wave_height",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_registry.async_get("sensor.river_water_temperature") is None
    assert entity_registry.async_get("sensor.river_next_high_tide")


async def test_conditions_when_enabled(
    hass: HomeAssistant, loaded: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    """Enabled condition sensors show this hour's values and the next tides."""
    for key in ("wind", "wave_height", "next_high_tide"):
        entity_registry.async_update_entity(f"sensor.harbor_{key}", disabled_by=None)
    await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done()

    wind = hass.states.get("sensor.harbor_wind")
    assert float(wind.state) == 6.1  # the middle of 5.4, 7.7 and 6.1 kt
    assert wind.attributes["unit_of_measurement"] == "kn"
    assert float(hass.states.get("sensor.harbor_wave_height").state) == 1.38
    tide = hass.states.get("sensor.harbor_next_high_tide")
    assert datetime.fromisoformat(tide.state) > datetime(2026, 11, 2, 22, tzinfo=UTC)
    assert tide.attributes["height"] > 0


async def test_rating_attributes(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    """The rating names its boat and reasons, and when it changes next."""
    state = hass.states.get("sensor.alex_harbor_rating")
    assert state.attributes["options"] == [
        "good",
        "caution",
        "not_recommended",
        "dangerous",
    ]
    assert state.attributes["boat"] == "Keelboat"
    assert state.attributes["reasons"] == ["waves"]
    assert state.attributes["next_rating"] == "caution"
    assert datetime.fromisoformat(state.attributes["next_change"]) > datetime(
        2026, 11, 2, 22, tzinfo=UTC
    )


async def test_no_score_at_night(
    hass: HomeAssistant, loaded: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Scores are for daylight; ratings carry on through the night."""
    freezer.move_to(datetime(2026, 11, 3, 6, tzinfo=UTC))  # 10 PM in San Diego
    await loaded.runtime_data.results.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.sam_river_score").state == STATE_UNKNOWN
    assert hass.states.get("sensor.sam_river_rating").state in (
        "good",
        "caution",
        "not_recommended",
        "dangerous",
    )
    assert hass.states.get("binary_sensor.sam_river_good_to_sail").state == "off"


async def test_removed_spot_takes_its_entities(
    hass: HomeAssistant, loaded: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    """Removing a spot removes its sensors from every sailor."""
    assert entity_registry.async_get("sensor.alex_river_rating")
    hass.config_entries.async_remove_subentry(loaded, "spot_river")
    await hass.async_block_till_done()
    assert entity_registry.async_get("sensor.alex_river_rating") is None
    assert entity_registry.async_get("binary_sensor.sam_river_good_to_sail") is None
    assert entity_registry.async_get("sensor.alex_harbor_rating")


async def test_unavailable_without_a_forecast(
    hass: HomeAssistant,
    sailcast_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """If the forecast can't be fetched, SailCast still loads, unavailable."""
    freezer.move_to(datetime(2026, 11, 2, 22, 36, tzinfo=UTC))
    aioclient_mock.get(open_meteo.FORECAST_URL, status=503)
    aioclient_mock.get(open_meteo.MARINE_URL, status=503)
    aioclient_mock.get(open_meteo.ENSEMBLE_URL, status=503)
    aioclient_mock.get(openfreemap.TILEJSON_URL, status=503)
    aioclient_mock.get(
        "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter", status=503
    )
    aioclient_mock.get("https://api.weather.gov/alerts/active", status=503)
    assert await hass.config_entries.async_setup(sailcast_entry.entry_id)
    await hass.async_block_till_done()
    for entity_id in (
        "sensor.alex_harbor_rating",
        "sensor.alex_next_sailing_window",
        "binary_sensor.harbor_marine_warning",
        "calendar.alex_sailing",
    ):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE, entity_id


async def test_warning_starts_and_ends_on_time(
    hass: HomeAssistant,
    sailcast_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The warning sensor changes when a warning starts or ends, not on the hour."""
    # It's 2:36 PM: an advisory ends at 2:45 and a gale warning starts at 2:52.
    aioclient_mock.get(
        f"{nws.API}/alerts/active",
        json={
            "features": [
                nws_alert(
                    "Small Craft Advisory",
                    "2026-11-02T14:00:00-08:00",
                    "2026-11-02T14:45:00-08:00",
                ),
                nws_alert(
                    "Gale Warning",
                    "2026-11-02T14:52:00-08:00",
                    "2026-11-02T20:00:00-08:00",
                ),
            ]
        },
    )
    mock_sources(aioclient_mock)
    await set_up(hass, sailcast_entry, freezer)
    for minute, expected in ((36, "on"), (45, "off"), (52, "on")):
        freezer.move_to(datetime(2026, 11, 2, 22, minute, 1, tzinfo=UTC))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        state = hass.states.get("binary_sensor.harbor_marine_warning")
        assert state.state == expected, minute


async def test_window_ends_on_time(
    hass: HomeAssistant, loaded: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Good to sail turns off as a window ends at sunset, not on the next hour.

    The next window moves on then too. Sam's window at the river today ends
    at sunset, a few minutes before the hour.
    """
    outlook = loaded.runtime_data.results.data.outlook("sailor_sam", "spot_river")
    window, after = [
        window
        for day in outlook.default.days
        for window in day.windows
        if window.end > RECORDED
    ][:2]
    assert window.end.minute
    for time, good, next_window in (
        (window.end - timedelta(minutes=1), "on", window.start),
        (window.end + timedelta(seconds=1), "off", after.start),
    ):
        freezer.move_to(time)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get("binary_sensor.sam_river_good_to_sail").state == good
        state = hass.states.get("sensor.sam_next_sailing_window")
        assert state.state == next_window.isoformat()


async def test_next_tide_moves_on_as_it_passes(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The next high tide moves on to the one after as it passes, not on the hour."""
    entity_registry.async_update_entity(
        "sensor.harbor_next_high_tide", disabled_by=None
    )
    await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done()
    # The top of the hour comes first, then the 3:30 PM high tide.
    for time, expected in (
        (datetime(2026, 11, 2, 23, 10, tzinfo=UTC), "2026-11-02T23:30:00+00:00"),
        (datetime(2026, 11, 2, 23, 30, 1, tzinfo=UTC), "2026-11-03T13:21:00+00:00"),
    ):
        freezer.move_to(time)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get("sensor.harbor_next_high_tide").state == expected
