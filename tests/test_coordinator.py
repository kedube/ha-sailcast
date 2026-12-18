"""Tests for fetching on a schedule and working out the results."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
import threading
from typing import Any
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.calendar.const import DATA_COMPONENT
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.sailcast import alerts as alert_sources
from custom_components.sailcast.const import CURRENT_MODEL, DOMAIN, NAME
from custom_components.sailcast.coordinator import (
    DAYS,
    FORECAST_INTERVAL,
    KEY_RETRY,
    REGIONS_WAIT,
    SAVE_DELAY,
    SAVED_KEY,
    SLOW_FORECAST_INTERVAL,
    STORAGE_KEY,
    TEXT_KEPT,
    AlertCoordinator,
    Budget,
    ResultsCoordinator,
    Saved,
    TextCoordinator,
)
from custom_components.sailcast.profiles import Profiles
from custom_components.sailcast.providers import (
    ProviderError,
    meteoalarm,
    noaa_coops,
    nws,
    open_meteo,
    worldtides,
)
from custom_components.sailcast.regions import Regions
from custom_components.sailcast.repairs import MARINE_FAILING, async_update_issues
from custom_components.sailcast.storage import DATA_STORE
from custom_components.sailcast.timeline import Alert

from .conftest import (
    BAY,
    BEGINNER,
    CRUISER,
    GARDA,
    HARBOR,
    KEELBOAT,
    RECORDED,
    RIVER,
    SAILOR,
    SOLENT,
    WORLD_RECORDED,
    fixture,
    mock_sources,
    mock_world,
    set_up,
    set_up_abroad,
)


def noaa_calls(aioclient_mock: AiohttpClientMocker) -> int:
    """Return how many prediction requests were made."""
    return sum(
        1
        for call in aioclient_mock.mock_calls
        if str(call[1]).startswith(noaa_coops.DATA_URL)
    )


async def test_budget(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    """Open-Meteo calls are counted as Open-Meteo counts them."""
    budget = loaded.runtime_data.budget
    assert budget.today == pytest.approx(
        open_meteo.forecast_calls(3)
        + open_meteo.marine_calls(2)
        + open_meteo.spread_calls(3)
    )


async def test_spots_take_the_sea_cell(
    hass: HomeAssistant, loaded: MockConfigEntry, sources: AiohttpClientMocker
) -> None:
    """Everything for the spots comes from Open-Meteo's sea cells.

    Left to itself, Open-Meteo picks a cell on land, where the wind is lighter.
    """
    cells = {
        url.query["hourly"]: url.query.get("cell_selection")
        for _, url, _, _ in sources.mock_calls
        if str(url).startswith(
            (open_meteo.FORECAST_URL, open_meteo.MARINE_URL, open_meteo.ENSEMBLE_URL)
        )
    }
    assert cells == {
        ",".join(open_meteo.FORECAST_VARIABLES): "sea",
        ",".join(open_meteo.MARINE_VARIABLES): "sea",
        open_meteo.SPREAD_VARIABLE: "sea",
    }


async def test_forecast_slows_near_the_limit(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """Near the daily limit, the forecast refreshes every three hours."""
    forecast = loaded.runtime_data.sources.forecast
    assert forecast.update_interval == FORECAST_INTERVAL
    loaded.runtime_data.budget.calls = 8000
    await forecast.async_refresh()
    assert forecast.update_interval == SLOW_FORECAST_INTERVAL


def test_budget_starts_again_each_day(freezer: FrozenDateTimeFactory) -> None:
    """The count starts again each day, in UTC."""
    freezer.move_to(RECORDED)
    budget = Budget()
    budget.add(10)
    assert budget.today == 10
    freezer.move_to(RECORDED + timedelta(days=1))
    assert budget.today == 0
    budget.add(3)
    assert budget.today == 3


async def test_predictions_are_kept_for_the_day(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    sources: AiohttpClientMocker,
    hass_storage: dict[str, Any],
) -> None:
    """Predictions are fetched once a day; a reload uses the saved ones."""
    assert STORAGE_KEY in hass_storage
    fetched = noaa_calls(sources)
    assert fetched == 7  # highs and lows plus hourly for 3 stations, 1 current
    await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done()
    assert noaa_calls(sources) == fetched
    assert hass.states.get("sensor.sam_river_rating").state == "good"


async def test_saved_predictions_outlast_an_outage(
    hass: HomeAssistant,
    sailcast_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """When NOAA is down, yesterday's predictions keep the tides going."""
    freezer.move_to(RECORDED)
    mock_sources(aioclient_mock)
    assert await hass.config_entries.async_setup(sailcast_entry.entry_id)
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(sailcast_entry.entry_id)
    saved = hass_storage[STORAGE_KEY]["data"]
    saved["fetched"] = dict.fromkeys(saved["fetched"], "2026-11-01")

    aioclient_mock.clear_requests()
    mock_sources(aioclient_mock, predictions=False)
    aioclient_mock.get(noaa_coops.DATA_URL, status=503)
    assert await hass.config_entries.async_setup(sailcast_entry.entry_id)
    await hass.async_block_till_done()

    predictions = sailcast_entry.runtime_data.sources.predictions
    assert not predictions.last_update_success
    assert set(predictions.data.tides) == {"9410166", "9410170", "9410196"}
    hours = sailcast_entry.runtime_data.results.data.conditions["spot_harbor"].hours
    assert hours[0].tide_height is not None


async def test_results_follow_the_sources(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """A new warning reaches the entities without waiting for the hour."""
    assert hass.states.get("binary_sensor.harbor_marine_warning").state == "off"
    now = datetime(2026, 11, 2, 22, tzinfo=UTC)
    gale = Alert(
        event="Gale Warning", zone="PZZ740", start=now, end=now + timedelta(hours=6)
    )
    loaded.runtime_data.sources.alerts.async_set_updated_data((gale,))
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.harbor_marine_warning").state == "on"
    assert hass.states.get("sensor.alex_harbor_rating").state == "dangerous"


async def test_now_moves_on_each_hour(
    hass: HomeAssistant, loaded: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """At the top of each hour, the entities move on to the new hour."""
    later = datetime(2026, 11, 3, 1, 0, 5, tzinfo=UTC)  # 5 PM, after sunset
    freezer.move_to(later)
    async_fire_time_changed(hass, later)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.sam_river_score").state == "unknown"
    assert hass.states.get("binary_sensor.sam_river_good_to_sail").state == "off"


async def test_no_zone_no_warnings_request(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Spots without a marine zone don't ask for warnings."""
    freezer.move_to(RECORDED)
    mock_sources(aioclient_mock)
    bay = BAY | {"data": BAY["data"] | {"marine_zone": None}}
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, data={}, subentries_data=[bay, KEELBOAT, SAILOR]
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not any("alerts" in str(call[1]) for call in aioclient_mock.mock_calls)
    assert hass.states.get("binary_sensor.bay_marine_warning") is None
    assert hass.states.get("sensor.alex_bay_rating").state == "not_recommended"


async def test_kept_warnings_are_not_repeated(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A failed source's warnings stay until they end, once each.

    A pin can ask more than one country, so while one fails, the other's
    warnings still come in fresh. One sent again, perhaps changed, replaces
    the copy kept from the failing country, and one the working country no
    longer sends goes.
    """
    freezer.move_to(WORLD_RECORDED)
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, data={}, subentries_data=[HARBOR, GARDA, SAILOR]
    )
    entry.add_to_hass(hass)
    warnings = AlertCoordinator(hass, entry, Profiles.from_entry(entry))
    garda = alert_sources.key(warnings.profiles.spots["spot_garda"])
    assert garda
    warnings.places[garda] = meteoalarm.Place((), ("IT", "AT"))

    def alert(event: str, hours: int, issuer: str) -> Alert:
        return Alert(
            event=event,
            zone=garda,
            start=WORLD_RECORDED,
            end=WORLD_RECORDED + timedelta(hours=hours),
            issuer=issuer,
        )

    storm, fog = alert("Thunderstorm", 3, "Italy"), alert("Fog", 3, "Italy")
    # Austria sends the same storm, and wind of its own.
    storm_there, wind = alert("Thunderstorm", 3, "Austria"), alert("Wind", 1, "Austria")
    answers: dict[str, list[Alert] | None] = {
        "IT": [storm, fog],
        "AT": [storm_there, wind],
    }

    async def fetch(
        _: Any, keys: Any, __: Any, places: Any, ___: Any
    ) -> alert_sources.Fetched:
        if garda not in keys:
            return alert_sources.Fetched()
        (country,) = places[garda].countries
        if (found := answers[country]) is None:
            return alert_sources.Fetched([], {garda: "busy"})
        return alert_sources.Fetched(list(found))

    with patch.object(alert_sources, "async_fetch", fetch):
        await warnings.async_refresh()
        assert set(warnings.data) == {storm, fog, storm_there, wind}
        # Austria's feed fails from here on; Italy's warnings keep coming in.
        answers["AT"] = None
        for _ in range(3):
            freezer.tick(timedelta(minutes=5))
            await warnings.async_refresh()
            assert set(warnings.data) == {storm, fog, wind}
        # Italy sends the storm again, lasting longer, and no fog.
        longer = replace(storm, end=storm.end + timedelta(hours=2))
        answers["IT"] = [longer]
        await warnings.async_refresh()
        assert set(warnings.data) == {longer, wind}
        freezer.tick(timedelta(hours=1))
        await warnings.async_refresh()
    assert warnings.data == (longer,)


@pytest.mark.parametrize("slow", [False, True])
async def test_regions_downloaded_in_the_background(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, slow: bool
) -> None:
    """A slow first download of MeteoAlarm's regions doesn't hold up warnings.

    Regions that come at once are used straight away. A download that takes
    longer goes on in the background, and the pin's warnings come after it.
    """
    freezer.move_to(WORLD_RECORDED)
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, data={}, subentries_data=[HARBOR, GARDA, SAILOR]
    )
    entry.add_to_hass(hass)
    warnings = AlertCoordinator(hass, entry, Profiles.from_entry(entry))
    garda = alert_sources.key(warnings.profiles.spots["spot_garda"])
    assert garda
    storm = Alert(
        event="Thunderstorm",
        zone=garda,
        start=WORLD_RECORDED,
        end=WORLD_RECORDED + timedelta(hours=3),
    )
    asked, downloaded = asyncio.Event(), asyncio.Event()

    async def place(_: Regions, latitude: float, longitude: float) -> Any:
        asked.set()
        await downloaded.wait()
        return meteoalarm.Place((), ("IT",))

    async def fetch(
        _: Any, keys: Any, __: Any, places: Any, ___: Any
    ) -> alert_sources.Fetched:
        if garda not in keys:
            return alert_sources.Fetched()
        if garda in places and places[garda].countries:
            return alert_sources.Fetched([storm])
        return alert_sources.Fetched([], {garda: "No regions yet"})

    with (
        patch.object(Regions, "async_place", place),
        patch.object(alert_sources, "async_fetch", fetch),
    ):
        refresh = hass.async_create_task(warnings.async_refresh())
        await asked.wait()
        if slow:
            # The clock is frozen, so the wait ends only when it's moved on.
            freezer.tick(timedelta(seconds=REGIONS_WAIT + 1))
            async_fire_time_changed(hass)
        else:
            downloaded.set()
        await refresh
        assert warnings.last_update_success
        assert warnings.data == (() if slow else (storm,))
        downloaded.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert warnings.data == (storm,)
    await warnings.async_shutdown()


async def test_no_results_yet(
    hass: HomeAssistant,
    sailcast_entry: MockConfigEntry,
    sources: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """If the first results can't be worked out, there are none, not an error."""
    with patch(
        "custom_components.sailcast.coordinator.compute", side_effect=ValueError
    ):
        await set_up(hass, sailcast_entry, freezer)
    results = sailcast_entry.runtime_data.results
    assert not results.last_update_success
    assert results.data.conditions == {}
    assert hass.states.get("sensor.alex_harbor_rating").state == STATE_UNAVAILABLE
    calendar = hass.data[DATA_COMPONENT].get_entity("calendar.alex_sailing")
    assert calendar
    assert hass.states.get("calendar.alex_sailing").state == STATE_UNAVAILABLE
    assert (
        await calendar.async_get_events(hass, RECORDED, RECORDED + timedelta(days=7))
        == []
    )


def _saved_warning(event: str, end: datetime) -> dict[str, Any]:
    return {
        "source": "",
        "event": event,
        "zone": "PZZ740",
        "start": (RECORDED - timedelta(hours=1)).isoformat(),
        "end": end.isoformat(),
    }


async def test_saved_state_outlasts_a_restart(
    hass: HomeAssistant,
    sailcast_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """Today's Open-Meteo count and a warning whose source is down outlast a restart.

    A warning that has ended is left behind.
    """
    freezer.move_to(RECORDED)
    hass_storage[SAVED_KEY] = {
        "version": 1,
        "key": SAVED_KEY,
        "data": {
            "budget": {"day": RECORDED.date().isoformat(), "calls": 5000.0},
            "warnings": [
                _saved_warning("Gale Warning", RECORDED + timedelta(hours=6)),
                _saved_warning("Dense Fog Advisory", RECORDED - timedelta(minutes=10)),
            ],
        },
    }
    # NWS is down as Home Assistant starts.
    aioclient_mock.get(f"{nws.API}/alerts/active", status=503)
    mock_sources(aioclient_mock)
    await set_up(hass, sailcast_entry, freezer)
    data = sailcast_entry.runtime_data
    alerts = data.sources.alerts
    assert not alerts.last_update_success
    assert [alert.event for alert in alerts.data] == ["Gale Warning"]
    assert hass.states.get("binary_sensor.harbor_marine_warning").state == "on"
    assert data.budget.today == pytest.approx(
        5000
        + open_meteo.forecast_calls(3)
        + open_meteo.marine_calls(2)
        + open_meteo.spread_calls(3)
    )


async def test_warning_kept_through_a_reload(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """A warning whose source fails stays when a settings change reloads SailCast."""
    gale = Alert(
        event="Gale Warning",
        zone="PZZ740",
        start=RECORDED - timedelta(hours=1),
        end=RECORDED + timedelta(hours=6),
    )
    with patch.object(
        alert_sources,
        "async_fetch",
        AsyncMock(return_value=alert_sources.Fetched([gale])),
    ):
        await loaded.runtime_data.sources.alerts.async_refresh()
    with patch.object(
        alert_sources,
        "async_fetch",
        AsyncMock(return_value=alert_sources.Fetched([], {"PZZ740": "busy"})),
    ):
        await hass.config_entries.async_reload(loaded.entry_id)
        await hass.async_block_till_done()
    data = loaded.runtime_data
    assert data.sources.alerts.data == (gale,)
    assert data.results.data.conditions["spot_harbor"].alerts == (gale,)


async def test_special_marine_warning_counts_after_it_ends(
    loaded: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A Special Marine Warning stays 30 minutes after it ends.

    NWS stops listing a warning once it's over, but this one still counts for
    half an hour, as after the last lightning. A gale warning goes at its end.
    """
    special = Alert(
        event="Special Marine Warning",
        zone="PZZ740",
        start=RECORDED - timedelta(minutes=30),
        end=RECORDED + timedelta(minutes=10),
    )
    gale = replace(special, event="Gale Warning")
    alerts = loaded.runtime_data.sources.alerts
    with patch.object(
        alert_sources,
        "async_fetch",
        AsyncMock(return_value=alert_sources.Fetched([special, gale])),
    ):
        await alerts.async_refresh()
    assert set(alerts.data) == {special, gale}
    with patch.object(
        alert_sources, "async_fetch", AsyncMock(return_value=alert_sources.Fetched())
    ):
        freezer.tick(timedelta(minutes=15))
        await alerts.async_refresh()
        assert alerts.data == (special,)
        freezer.tick(timedelta(minutes=30))
        await alerts.async_refresh()
        assert alerts.data == ()


async def test_warnings_kept_while_regions_cant_be_read(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A saved MeteoAlarm warning stays while its pin's regions can't be read.

    Without the regions the pin can't be asked by country, so it fails under
    no country, for every country it had.
    """
    freezer.move_to(WORLD_RECORDED)
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, data={}, subentries_data=[HARBOR, GARDA, SAILOR]
    )
    entry.add_to_hass(hass)
    warnings = AlertCoordinator(hass, entry, Profiles.from_entry(entry))
    garda = alert_sources.key(warnings.profiles.spots["spot_garda"])
    assert garda
    wind = Alert(
        event="Wind",
        zone=garda,
        start=WORLD_RECORDED,
        end=WORLD_RECORDED + timedelta(hours=3),
        issuer="Italy",
    )
    warnings.saved.warnings = (("IT", wind),)

    async def fetch(
        _: Any, keys: Any, __: Any, ___: Any, ____: Any
    ) -> alert_sources.Fetched:
        return alert_sources.Fetched(
            [], {key: "no regions" for key in keys if key == garda}
        )

    with (
        patch.object(alert_sources, "async_fetch", fetch),
        patch.object(warnings, "_async_wait_for_places", AsyncMock()),
    ):
        await warnings.async_refresh()
    assert warnings.data == (wind,)


async def test_quiet_counts_from_the_last_reading(hass: HomeAssistant) -> None:
    """A source that goes quiet counts from its last reading.

    The time saved moves on an hour at a time, but the exact one is kept
    while SailCast runs, so a quiet station isn't reported early.
    """
    saved = Saved(hass)
    ten = RECORDED.replace(minute=0)
    assert saved.heard_from("buoy:46258", ten, ten) == ten
    later = ten + timedelta(minutes=59)
    assert saved.heard_from("buoy:46258", later, later) == later
    assert saved.heard["buoy:46258"] == ten
    assert saved.heard_from("buoy:46258", None, ten + timedelta(hours=1)) == later


async def test_saved_round_trip(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """The count, the repair issues' times and the warnings are saved and read back.

    The count starts again the next UTC day, and a file that can't be read
    is ignored.
    """
    freezer.move_to(RECORDED.replace(hour=1))
    now = dt_util.utcnow()
    saved = Saved(hass)
    await saved.async_load()
    saved.budget.add(12.5)
    heard = now - timedelta(hours=2)
    assert saved.heard_from("buoy:46258", heard, now) == heard
    saved.failing.setdefault("predictions", {})["tide:9410170"] = now
    gale = Alert(
        event="Gale Warning",
        zone="PZZ740",
        start=now,
        end=now + timedelta(hours=6),
        issuer="NWS San Diego CA",
    )
    saved.warnings = (("", gale),)
    freezer.tick(timedelta(seconds=SAVE_DELAY + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert SAVED_KEY in hass_storage

    again = Saved(hass)
    await again.async_load()
    assert again.budget.today == 12.5
    assert again.heard == {"buoy:46258": heard}
    assert again.failing == {"predictions": {"tide:9410170": now}}
    assert again.warnings == (("", gale),)

    freezer.tick(timedelta(days=1))
    tomorrow = Saved(hass)
    await tomorrow.async_load()
    assert tomorrow.budget.today == 0

    hass_storage[SAVED_KEY]["data"] = {"heard": {"buoy:46258": "yesterday"}}
    unreadable = Saved(hass)
    await unreadable.async_load()
    assert unreadable.heard == {}


async def test_change_while_results_are_worked_out(
    hass: HomeAssistant, loaded: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A change made while the results are being worked out isn't lost.

    On small hardware that can take longer than the refresh's one-second
    cooldown; the refresh asked for meanwhile comes once it's done.
    """
    results = loaded.runtime_data.results
    day = date(2026, 11, 5)
    started, gate = threading.Event(), threading.Event()
    given: list[Any] = []
    compute = ResultsCoordinator._compute

    def slow(self: ResultsCoordinator, *args: Any) -> Any:
        given.append(args[-1])
        if len(given) == 1:
            started.set()
            gate.wait(5)
        return compute(self, *args)

    with patch.object(ResultsCoordinator, "_compute", slow):
        first = hass.async_create_task(results.async_request_refresh())
        assert await hass.async_add_executor_job(started.wait, 5)
        # The sailor isn't sailing that day after all, as the panel says.
        hass.data[DATA_STORE].set_hours("sailor_alex", day, None)
        await results.async_request_refresh()
        freezer.tick(timedelta(seconds=1.5))
        async_fire_time_changed(hass)
        gate.set()
        await first
        await hass.async_block_till_done()
        freezer.tick(timedelta(seconds=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert len(given) == 2
    assert day in given[1]["sailor_alex"]
    outlook = results.data.outlook("sailor_alex", "spot_harbor")
    assert outlook
    assert outlook.changes[day] is None


async def test_refused_worldtides_key_asked_again_later(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refused key is tried again after a while, such as once credits are bought.

    Its own repair issue says what's wrong; the tides don't count as failing too.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        data={},
        options={"worldtides_key": "wrong"},
        subentries_data=[SOLENT, KEELBOAT, BEGINNER],
    )
    entry.add_to_hass(hass)
    mock_world(aioclient_mock)
    await set_up_abroad(hass, entry, freezer)

    def asked() -> int:
        return sum(worldtides.API in str(call[1]) for call in aioclient_mock.mock_calls)

    predictions = entry.runtime_data.sources.predictions
    assert asked() == 1
    freezer.tick(timedelta(hours=1, minutes=1))
    await predictions.async_refresh()
    assert asked() == 1
    freezer.tick(KEY_RETRY)
    await predictions.async_refresh()
    assert asked() == 2
    freezer.tick(timedelta(days=1))
    await predictions.async_refresh()
    assert predictions.failing == {}
    async_update_issues(hass, entry.runtime_data, dt_util.utcnow())
    issues = {issue for domain, issue in ir.async_get(hass).issues if domain == DOMAIN}
    assert "worldtides_key_rejected" in issues
    assert not any(issue.startswith("failing_tide") for issue in issues)


async def test_failing_predictions_outlast_a_reload(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    sources: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A settings change doesn't start a failing station's day again."""
    sources.clear_requests()
    sources.get(noaa_coops.DATA_URL, status=500)
    freezer.move_to(RECORDED + timedelta(days=1))
    predictions = loaded.runtime_data.sources.predictions
    await predictions.async_refresh()
    since = predictions.failing["tide:9410196"]
    freezer.tick(timedelta(hours=20))
    await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done()
    data = loaded.runtime_data
    assert data.sources.predictions.failing["tide:9410196"] == since
    async_update_issues(hass, data, since + timedelta(days=1))
    assert ir.async_get(hass).async_get_issue(DOMAIN, "failing_tide_9410196")


async def test_one_bad_tide_source_fails_alone(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An unexpected error from one tide source doesn't stop the others."""
    mock_sources(aioclient_mock)
    odd = HARBOR | {"data": HARBOR["data"] | {"tide_station": "x:y"}}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        data={},
        subentries_data=[odd, BAY, KEELBOAT, SAILOR],
    )
    entry.add_to_hass(hass)
    await set_up(hass, entry, freezer)
    data = entry.runtime_data
    predictions = data.sources.predictions
    assert predictions.last_update_success
    assert set(predictions.data.tides) == {"9410166"}
    assert "tide:x:y" in predictions.failing
    async_update_issues(hass, data, dt_util.utcnow() + timedelta(days=1))
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "failing_tide_x:y")
    assert issue
    assert issue.translation_placeholders["provider"] == "x"


async def test_failing_marine_data(
    hass: HomeAssistant,
    sailcast_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Wave forecasts failing for half a day are a repair issue, through a reload."""
    aioclient_mock.get(open_meteo.MARINE_URL, status=503)
    mock_sources(aioclient_mock)
    await set_up(hass, sailcast_entry, freezer)
    since = sailcast_entry.runtime_data.sources.marine.failing["marine"]
    await hass.config_entries.async_reload(sailcast_entry.entry_id)
    await hass.async_block_till_done()
    data = sailcast_entry.runtime_data
    assert data.sources.marine.failing["marine"] == since
    registry = ir.async_get(hass)
    async_update_issues(hass, data, since + MARINE_FAILING - timedelta(minutes=1))
    assert registry.async_get_issue(DOMAIN, "failing_marine") is None
    async_update_issues(hass, data, since + MARINE_FAILING)
    issue = registry.async_get_issue(DOMAIN, "failing_marine")
    assert issue
    assert issue.translation_placeholders == {"spots": "Bay, Harbor"}
    # Once the wave forecast comes again, the issue goes.
    aioclient_mock.clear_requests()
    mock_sources(aioclient_mock)
    await data.sources.marine.async_refresh()
    assert data.sources.marine.failing == {}
    async_update_issues(hass, data, since + MARINE_FAILING)
    assert registry.async_get_issue(DOMAIN, "failing_marine") is None


async def test_regions_failure_logged_once_a_try(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While MeteoAlarm's regions can't be had, the log says so once each try.

    The download waits an hour after failing, then twice as long each time.
    """
    freezer.move_to(WORLD_RECORDED)
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, data={}, subentries_data=[GARDA, SAILOR]
    )
    entry.add_to_hass(hass)
    warnings = AlertCoordinator(hass, entry, Profiles.from_entry(entry))

    async def place(*_: Any) -> meteoalarm.Place:
        raise ProviderError("MeteoAlarm's regions couldn't be downloaded")

    def logged() -> int:
        return sum(
            record.levelname == "WARNING"
            and "Couldn't get MeteoAlarm's regions" in record.getMessage()
            for record in caplog.records
        )

    with patch.object(Regions, "async_place", place):
        for _ in range(6):
            await warnings.async_refresh()
            freezer.tick(timedelta(minutes=5))
        assert logged() == 1
        freezer.tick(timedelta(hours=1))
        await warnings.async_refresh()
        assert logged() == 2
        freezer.tick(timedelta(hours=1, minutes=1))
        await warnings.async_refresh()
        assert logged() == 2
        freezer.tick(timedelta(hours=1))
        await warnings.async_refresh()
        assert logged() == 3
    await hass.async_block_till_done(wait_background_tasks=True)
    await warnings.async_shutdown()


async def test_requests_cover_the_whole_week(
    loaded: MockConfigEntry, sources: AiohttpClientMocker
) -> None:
    """The forecast, waves and spread cover all seven local days, in any time zone.

    Open-Meteo's days are UTC days, so far west of UTC the seventh local day
    runs on into the next UTC day.
    """
    spans = {
        (int(url.query["past_days"]), int(url.query["forecast_days"]))
        for _, url, _, _ in sources.mock_calls
        if str(url).startswith(
            (open_meteo.FORECAST_URL, open_meteo.MARINE_URL, open_meteo.ENSEMBLE_URL)
        )
    }
    assert len(spans) == 1
    ((past, ahead),) = spans
    for name in ("Pacific/Honolulu", "US/Pacific", "Pacific/Kiritimati"):
        zone = ZoneInfo(name)
        for hour in range(24):
            now = RECORDED.replace(hour=hour, minute=30)
            today = now.astimezone(zone).date()
            first = datetime.combine(now.date() - timedelta(days=past), time(), UTC)
            end = datetime.combine(now.date() + timedelta(days=ahead), time(), UTC)
            assert first <= datetime.combine(today, time(), zone)
            assert end >= datetime.combine(today + timedelta(days=DAYS), time(), zone)
    conditions = loaded.runtime_data.results.data.conditions["spot_harbor"]
    assert len(conditions.days) == DAYS


async def test_written_forecast_kept_while_failing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A zone's written forecast stays while it can't be fetched, for a day.

    Spots with warnings at the pin have no written forecast to fetch.
    """
    freezer.move_to(RECORDED)
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, data={}, subentries_data=[HARBOR, GARDA, SAILOR]
    )
    entry.add_to_hass(hass)
    profiles = Profiles.from_entry(entry)
    texts = TextCoordinator(hass, entry, profiles)
    text = nws.parse_zone_forecast(fixture("nws_zone_forecast_PZZ740"))
    answers: list[Any] = [text]
    asked: list[str] = []

    async def fetch(_: Any, kept: str) -> Any:
        asked.append(kept)
        if isinstance(answer := answers[-1], Exception):
            raise answer
        return answer

    with patch.object(alert_sources, "async_fetch_text", fetch):
        await texts.async_refresh()
        assert asked == ["PZZ740"]
        assert texts.data == {"PZZ740": text}
        answers.append(ProviderError("busy"))
        freezer.tick(timedelta(hours=3))
        await texts.async_refresh()
        assert not texts.last_update_success
        assert texts.data == {"PZZ740": text}


async def test_old_written_forecast_left_out(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """A spot's conditions have its zone's written forecast, until it's a day old."""
    data = loaded.runtime_data
    spot = data.profiles.spots["spot_harbor"]
    zone = dt_util.get_default_time_zone()
    text = data.sources.texts.data["PZZ740"]
    assert text is not None

    def conditions(now: datetime) -> Any:
        return data.sources.conditions(spot, now.astimezone(zone).date(), zone, now)

    assert conditions(RECORDED).marine_text is text
    assert conditions(text.issued + TEXT_KEPT).marine_text is None


async def test_rough_currents_from_the_ocean_model(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A spot that picks the ocean model's currents gets them; NOAA isn't asked."""
    rough = ConfigSubentryData(
        **{**BAY, "data": {**BAY["data"], "current_station": CURRENT_MODEL}}
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        data={},
        subentries_data=[HARBOR, rough, RIVER, KEELBOAT, CRUISER, SAILOR, BEGINNER],
    )
    entry.add_to_hass(hass)
    places = fixture("open_meteo_marine")
    for place in places:
        count = len(place["hourly"]["time"])
        place["hourly"]["ocean_current_velocity"] = [0.7] * count
        place["hourly"]["ocean_current_direction"] = [90] * count
    # Answered before the recorded marine data, which has no currents.
    aioclient_mock.get(
        open_meteo.MARINE_URL,
        params={"hourly": ",".join(open_meteo.MARINE_VARIABLES)},
        json=places,
    )
    mock_sources(aioclient_mock)
    await set_up(hass, entry, freezer)

    conditions = entry.runtime_data.results.data.conditions
    hours = conditions["spot_bay"].hours
    assert {(hour.current, hour.current_source) for hour in hours} == {(0.7, "model")}
    assert all(hour.ground_wind is not None for hour in hours)
    assert conditions["spot_bay"].current_events == ()
    # The harbor didn't pick it, so it has no current.
    assert all(hour.current is None for hour in conditions["spot_harbor"].hours)
    # Highs and lows plus hourly heights for 3 tide stations, and no current.
    assert noaa_calls(aioclient_mock) == 6
