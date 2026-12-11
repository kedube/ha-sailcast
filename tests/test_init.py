"""Tests for loading SailCast and its panel."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from types import MappingProxyType
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL, DATA_PANELS
from homeassistant.config_entries import (
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigSubentry,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.sailcast import SHORELINE_CHECK
from custom_components.sailcast.const import DOMAIN, NAME, SUBENTRY_BOAT
from custom_components.sailcast.coordinator import SLOW_DOWN_AT
from custom_components.sailcast.repairs import async_update_issues
from custom_components.sailcast.shoreline import Shorelines
from custom_components.sailcast.storage import DATA_STORE

from .conftest import set_up

# Every file SailCast saves, by the end of its key.
SAVED_FILES = (
    "briefings",
    "panel",
    "predictions",
    "shoreline",
    "sources",
    "summaries",
    "meteoalarm_regions",
)


async def test_panel_added_and_removed(
    hass: HomeAssistant,
    full_entry: MockConfigEntry,
    mock_http: MagicMock,
    sources: AiohttpClientMocker,
) -> None:
    """Loading adds the panel to the sidebar, and turning SailCast off removes it.

    A reload keeps it, so a settings change doesn't send anyone elsewhere.
    The dashboard card's loader comes and goes with it.
    """
    assert await hass.config_entries.async_setup(full_entry.entry_id)
    await hass.async_block_till_done()
    assert full_entry.state is ConfigEntryState.LOADED

    panel = hass.data[DATA_PANELS]["sailcast"]
    assert panel.sidebar_title == "SailCast"
    assert panel.sidebar_icon == "mdi:sail-boat"
    assert not panel.require_admin
    custom = panel.config["_panel_custom"]
    assert custom["name"] == "sailcast-panel"
    assert custom["module_url"].startswith("/sailcast_static/sailcast-panel.js?v=")
    assert custom["embed_iframe"] is False
    mock_http.async_register_static_paths.assert_awaited_once()
    (card,) = hass.data[DATA_EXTRA_MODULE_URL].urls
    assert card.startswith("/sailcast_static/sailcast-card.js?v=")

    assert await hass.config_entries.async_reload(full_entry.entry_id)
    assert hass.data[DATA_PANELS]["sailcast"] is panel
    assert hass.data[DATA_EXTRA_MODULE_URL].urls == {card}

    await hass.config_entries.async_set_disabled_by(
        full_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert "sailcast" not in hass.data[DATA_PANELS]
    assert not hass.data[DATA_EXTRA_MODULE_URL].urls


async def test_panel_removed_with_entry(
    hass: HomeAssistant, full_entry: MockConfigEntry, sources: AiohttpClientMocker
) -> None:
    """Deleting SailCast removes its panel."""
    assert await hass.config_entries.async_setup(full_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_remove(full_entry.entry_id)
    assert "sailcast" not in hass.data[DATA_PANELS]


async def test_saved_data_removed_with_entry(
    hass: HomeAssistant,
    full_entry: MockConfigEntry,
    sources: AiohttpClientMocker,
    hass_storage: dict[str, Any],
) -> None:
    """Deleting SailCast deletes what it saved, also what was saved before a start."""
    for key in (f"sailcast.{name}" for name in SAVED_FILES):
        hass_storage[key] = {"version": 1, "key": key, "data": {}}
    assert await hass.config_entries.async_setup(full_entry.entry_id)
    await hass.async_block_till_done()
    store = hass.data[DATA_STORE]
    store.set_preferences("user1", {"spot": "spot_harbor"})

    await hass.config_entries.async_remove(full_entry.entry_id)
    await hass.async_block_till_done()
    assert [key for key in hass_storage if key.startswith("sailcast.")] == []
    # Added again, SailCast starts afresh.
    assert store.preferences("user1") == {}


async def test_saved_data_removed_when_never_set_up(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """SailCast turned off before a restart still deletes what it saved.

    Home Assistant doesn't set up an integration whose only entry is turned
    off, so nothing of SailCast's was loaded when it's deleted.
    """
    for key in (f"sailcast.{name}" for name in SAVED_FILES):
        hass_storage[key] = {"version": 1, "key": key, "data": {}}
    entry = MockConfigEntry(
        domain=DOMAIN, title=NAME, data={}, disabled_by=ConfigEntryDisabler.USER
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert [key for key in hass_storage if key.startswith("sailcast.")] == []


async def test_issues_cleared_when_turned_off(
    hass: HomeAssistant,
    full_entry: MockConfigEntry,
    sources: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Turning SailCast off clears its repair issues; a reload keeps them."""
    await set_up(hass, full_entry, freezer)
    full_entry.runtime_data.budget.add(SLOW_DOWN_AT)
    async_update_issues(hass, full_entry.runtime_data, dt_util.utcnow())
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, "budget_low")
    assert await hass.config_entries.async_reload(full_entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, "budget_low")
    await hass.config_entries.async_set_disabled_by(
        full_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert not [issue for domain, issue in registry.issues if domain == DOMAIN]


async def test_profile_change_reloads(
    hass: HomeAssistant,
    full_entry: MockConfigEntry,
    mock_http: MagicMock,
    sources: AiohttpClientMocker,
) -> None:
    """Adding a profile reloads the entry with the new profile."""
    assert await hass.config_entries.async_setup(full_entry.entry_id)
    await hass.async_block_till_done()
    assert len(full_entry.runtime_data.profiles.boats) == 2

    hass.config_entries.async_add_subentry(
        full_entry,
        ConfigSubentry(
            data=MappingProxyType({"size_class": "dinghy", "length": 4.2}),
            subentry_type=SUBENTRY_BOAT,
            title="Dinghy",
            unique_id=None,
        ),
    )
    await hass.async_block_till_done()

    assert full_entry.state is ConfigEntryState.LOADED
    assert len(full_entry.runtime_data.profiles.boats) == 3
    assert "sailcast" in hass.data[DATA_PANELS]
    # The module is served once, however often the entry reloads.
    mock_http.async_register_static_paths.assert_awaited_once()


async def test_change_during_setup(
    hass: HomeAssistant,
    full_entry: MockConfigEntry,
    mock_http: MagicMock,
    sources: AiohttpClientMocker,
) -> None:
    """A profile added while SailCast sets up still reaches it.

    Setup reads the profiles before it fetches, so it reloads once it's done.
    """
    dinghy = ConfigSubentry(
        data=MappingProxyType({"size_class": "dinghy", "length": 4.2}),
        subentry_type=SUBENTRY_BOAT,
        title="Dinghy",
        unique_id=None,
    )
    load = Shorelines.async_load

    async def add_while_loading(shorelines: Shorelines) -> None:
        if dinghy.subentry_id not in full_entry.subentries:
            hass.config_entries.async_add_subentry(full_entry, dinghy)
        await load(shorelines)

    with patch.object(Shorelines, "async_load", add_while_loading):
        # The reload may already be under way when setup returns, so only how
        # things end up counts.
        await hass.config_entries.async_setup(full_entry.entry_id)
        await hass.async_block_till_done()

    assert full_entry.state is ConfigEntryState.LOADED
    assert dinghy.subentry_id in full_entry.runtime_data.profiles.boats


async def test_shoreline_check_stops_with_entry(
    hass: HomeAssistant,
    full_entry: MockConfigEntry,
    sources: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The hourly shoreline check is the entry's, so deleting SailCast stops it.

    Otherwise it could save the pins again after their file was deleted.
    """
    await set_up(hass, full_entry, freezer)
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def measure_pins(_: Shorelines, pins: Iterable[Any]) -> bool:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()
            raise
        return False

    with patch.object(Shorelines, "async_measure_pins", measure_pins):
        freezer.tick(SHORELINE_CHECK)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert started.is_set()
        await hass.config_entries.async_remove(full_entry.entry_id)
        await hass.async_block_till_done()
        assert stopped.is_set()
