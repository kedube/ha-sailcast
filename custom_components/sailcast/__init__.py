"""SailCast: sailing forecasts, safety ratings and sailing windows."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, llm
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_time_interval,
    async_track_utc_time_change,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .assist import NAME as ASSIST_NAME, SailCastAPI
from .briefing import DATA_BRIEFINGS, Briefings, async_remove_old
from .const import DOMAIN, SIGNAL_UPDATED
from .coordinator import (
    DATA_SAVED,
    SailCastConfigEntry,
    SailCastData,
    Saved,
    async_remove_accuracy,
    async_remove_predictions,
    get_saved,
)
from .lightning import LightningWatch
from .panel import async_register_panel, async_remove_panel
from .profiles import Profiles
from .regions import DATA_REGIONS, Regions
from .repairs import async_clear_issues, async_update_issues
from .services import async_register_services
from .shoreline import DATA_SHORELINES, Shorelines
from .storage import DATA_STORE, SailCastStore
from .websocket_api import async_register_commands

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.CALENDAR, Platform.SENSOR]
# Pins whose shoreline couldn't be measured are tried again this often.
SHORELINE_CHECK: Final = timedelta(hours=1)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Load saved preferences and planned sails, and register the commands.

    Ask SailCast's tools are offered to conversation agents from here, so a
    reload doesn't take them away from an agent that uses them.
    """
    store = SailCastStore(hass)
    await store.async_load()
    hass.data[DATA_STORE] = store
    async_register_commands(hass)
    async_register_services(hass)
    llm.async_register_api(hass, SailCastAPI(hass=hass, id=DOMAIN, name=ASSIST_NAME))
    # The day summaries before 1.00 were replaced by the briefing.
    hass.async_create_background_task(async_remove_old(hass), "sailcast old summaries")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SailCastConfigEntry) -> bool:
    """Start fetching, rate every spot, and add the entities and panel.

    A source that's down doesn't stop setup; its entities show as unavailable
    until it's back.
    """
    # Adding, editing or removing a spot, boat or sailor updates the entry.
    # Listening before the profiles are read means a change made while setup
    # fetches still reloads SailCast once setup is done.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    # The calls counted today, the repair issues' times, the warnings kept
    # while their source fails and the latest lightning strikes, saved
    # before a restart.
    await get_saved(hass).async_load()
    data = SailCastData.create(
        hass, entry, Profiles.from_entry(entry), hass.data[DATA_STORE]
    )
    for source in data.sources.all:
        await source.async_refresh()
    # Shorelines measured before are read first, so the first results have
    # them; only new pins are measured in the background.
    await data.sources.shorelines.async_load()
    await data.briefings.async_load()
    await data.results.async_refresh()
    for unsubscribe in data.results.async_follow_sources():
        entry.async_on_unload(unsubscribe)
    # A lightning strike close to a spot makes the next half hour dangerous,
    # so the results are worked out again at once, and when it's over.
    entry.async_on_unload(
        LightningWatch(
            hass,
            data.profiles.spots.values(),
            data.saved.strikes,
            data.results.async_refresh_soon,
        ).async_start()
    )
    entry.async_on_unload(
        async_track_utc_time_change(
            hass, data.results.async_new_hour, minute=0, second=5
        )
    )
    entry.runtime_data = data

    @callback
    def _async_results_changed() -> None:
        """Tell open panels, check planned sails and new windows, update issues."""
        async_dispatcher_send(hass, SIGNAL_UPDATED)
        if data.results.last_update_success:
            data.watch.async_check(data.results.data, data.results.wording)
        entry.async_create_background_task(
            hass, data.planner.async_sync(), "sailcast planned sails"
        )
        async_update_issues(hass, data, dt_util.utcnow())

    entry.async_on_unload(data.results.async_add_listener(_async_results_changed))
    # How the models did lately is worked out in the background, once a day,
    # and open panels are told when it changes.
    entry.async_on_unload(
        data.sources.accuracy.async_add_listener(
            lambda: async_dispatcher_send(hass, SIGNAL_UPDATED)
        )
    )
    entry.async_create_background_task(
        hass, data.sources.accuracy.async_refresh(), "sailcast accuracy"
    )

    async def _async_measure_shorelines() -> None:
        """Measure new pins' shorelines, and rate again with them."""
        pins = [
            (spot.latitude, spot.longitude) for spot in data.profiles.spots.values()
        ]
        if await data.sources.shorelines.async_measure_pins(pins):
            await data.results.async_request_refresh()

    @callback
    def _async_check_shorelines(_: datetime | None = None) -> None:
        """Measure as the entry's own task, which unloading stops."""
        entry.async_create_background_task(
            hass, _async_measure_shorelines(), "sailcast shorelines"
        )

    _async_check_shorelines()
    entry.async_on_unload(
        async_track_time_interval(hass, _async_check_shorelines, SHORELINE_CHECK)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_panel(hass)

    @callback
    def _async_started(_: HomeAssistant) -> None:
        _async_results_changed()

    # Calendars may still be loading while Home Assistant starts.
    entry.async_on_unload(async_at_started(hass, _async_started))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SailCastConfigEntry) -> bool:
    """Remove the entities, and the panel and repair issues if SailCast is turned off.

    A reload after a settings change keeps the panel, so it stays open, and
    the issues, which are checked again with the next results.
    """
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and entry.disabled_by is not None:
        async_remove_panel(hass)
        async_clear_issues(hass)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: SailCastConfigEntry) -> None:
    """Remove the panel, repair issues and saved data when SailCast is deleted.

    Events SailCast added to calendars stay, since the calendars are yours.
    """
    async_remove_panel(hass)
    async_clear_issues(hass)
    # A new one deletes a file saved before Home Assistant started, such as
    # when SailCast was turned off then and hasn't been set up since.
    await (hass.data.get(DATA_STORE) or SailCastStore(hass)).async_remove()
    await (hass.data.get(DATA_SAVED) or Saved(hass)).async_remove()
    await (hass.data.pop(DATA_SHORELINES, None) or Shorelines(hass)).async_remove()
    await (hass.data.pop(DATA_BRIEFINGS, None) or Briefings(hass)).async_remove()
    await async_remove_old(hass)
    await (hass.data.pop(DATA_REGIONS, None) or Regions(hass)).async_remove()
    await async_remove_predictions(hass)
    await async_remove_accuracy(hass)


async def _async_update_listener(
    hass: HomeAssistant, entry: SailCastConfigEntry
) -> None:
    """Reload, so everything uses the changed profiles."""
    hass.config_entries.async_schedule_reload(entry.entry_id)
