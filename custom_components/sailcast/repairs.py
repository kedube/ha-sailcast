"""Repair issues: what only you can fix, in Settings → System → Repairs.

SailCast raises an issue when a spot's pin is on land, when a buoy, airport or
one of your sensors has sent nothing for half a day, when Open-Meteo's wave
forecast has failed for half a day, when a tide or current source has failed
for a day, when WorldTides' key is missing or refused, and when Open-Meteo's
free daily calls run low. Each issue clears itself once things are right
again. The times they count from are saved, so a reload or restart doesn't
start them again.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from . import tides
from .const import CONF_CURRENT_STATION, CONF_TIDE_STATION, DOMAIN
from .coordinator import SLOW_DOWN_AT, Observed, stations
from .providers import Readings

if TYPE_CHECKING:
    from .coordinator import SailCastData
    from .profiles import Spot

# A source that's sent nothing for this long has gone quiet.
QUIET: Final = timedelta(hours=12)
# Tide and current predictions are fetched daily, so a day of failures counts.
FAILING: Final = timedelta(days=1)
# Marine data is fetched every three hours; half a day is four tries.
MARINE_FAILING: Final = timedelta(hours=12)
PROVIDERS: Final = {
    tides.NOAA: "NOAA",
    tides.CHS: "Canadian Hydrographic Service",
    tides.RWS: "Rijkswaterstaat",
    tides.KARTVERKET: "Kartverket",
    tides.WORLDTIDES: "WorldTides",
    tides.MODEL: "Open-Meteo",
}


type Issues = dict[str, tuple[str, dict[str, str]]]


@callback
def async_update_issues(hass: HomeAssistant, data: SailCastData, now: datetime) -> None:
    """Raise the issues that apply now, and clear the rest."""
    wanted: Issues = {}
    _pins_on_land(data, wanted)
    watched = _quiet_stations(data, now, wanted)
    watched |= _quiet_sensors(hass, data, now, wanted)
    data.saved.keep_heard(watched)
    _failing_marine(data, now, wanted)
    _failing_predictions(data, now, wanted)
    _worldtides_key(data, wanted)
    if data.budget.today >= SLOW_DOWN_AT:
        # A narrow space between thousands reads the same in every language;
        # a comma would read as a decimal in most of Europe.
        calls = f"{data.budget.today:,.0f}".replace(",", "\u202f")
        wanted["budget_low"] = ("budget_low", {"calls": calls})
    for issue_id, (key, placeholders) in wanted.items():
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders=placeholders,
        )
    async_clear_issues(hass, keep=wanted.keys())


def _pins_on_land(data: SailCastData, wanted: Issues) -> None:
    for spot in data.profiles.spots.values():
        shoreline = data.sources.shoreline(spot)
        if shoreline is not None and not shoreline.on_water:
            wanted[f"pin_on_land_{spot.id}"] = ("pin_on_land", {"spot": spot.name})


def _quiet_stations(data: SailCastData, now: datetime, wanted: Issues) -> set[str]:
    """Raise an issue for each buoy and airport quiet for long; return their keys."""
    observed = data.sources.observations.data or Observed()
    spots = list(data.profiles.spots.values())
    watched = stations(data.profiles)
    for key, station in watched.items():
        latest = (observed.readings.get(key) or Readings()).latest
        if now - data.saved.heard_from(key, latest, now) < QUIET:
            continue
        users = [spot for spot in spots if getattr(spot, station.kind) == station.id]
        wanted[f"quiet_{station.kind}_{station.id}"] = (
            f"quiet_{station.kind}",
            {
                "station": _label(users, station.kind, station.id),
                "spots": _names(users),
            },
        )
    return set(watched)


def _failing_marine(data: SailCastData, now: datetime, wanted: Issues) -> None:
    since = data.sources.marine.failing.get("marine")
    users = [spot for spot in data.profiles.spots.values() if spot.open_water]
    if since is None or now - since < MARINE_FAILING or not users:
        return
    wanted["failing_marine"] = ("failing_marine", {"spots": _names(users)})


def _failing_predictions(data: SailCastData, now: datetime, wanted: Issues) -> None:
    spots = list(data.profiles.spots.values())
    for key, since in data.sources.predictions.failing.items():
        if now - since < FAILING:
            continue
        kind, _, source = key.partition(":")
        if kind == "tide":
            users = [spot for spot in spots if tides.key(spot) == source]
            provider = tides.provider(source)
            if provider == tides.NOAA:
                station = _label(users, CONF_TIDE_STATION, source)
            else:
                # Name the source as it was saved, not by its ID or position.
                station = next(
                    (
                        name
                        for spot in users
                        if (name := spot.source_names.get(CONF_TIDE_STATION))
                    ),
                    source.partition(":")[2],
                )
        else:
            users = [spot for spot in spots if spot.current_station == source]
            provider = tides.NOAA
            station = _label(users, CONF_CURRENT_STATION, source)
        wanted[f"failing_{kind}_{source}"] = (
            f"failing_{kind}",
            {
                "station": station,
                "spots": _names(users),
                "provider": PROVIDERS.get(provider, provider),
            },
        )


def _worldtides_key(data: SailCastData, wanted: Issues) -> None:
    problem = data.sources.predictions.key_problem
    users = [
        spot
        for spot in data.profiles.spots.values()
        if spot.tide_station == tides.WORLDTIDES
    ]
    if not problem or not users:
        return
    if problem == "missing":
        wanted["worldtides_key_missing"] = (
            "worldtides_key_missing",
            {"spots": _names(users)},
        )
    else:
        wanted["worldtides_key_rejected"] = (
            "worldtides_key_rejected",
            {"error": problem, "spots": _names(users)},
        )


def _quiet_sensors(
    hass: HomeAssistant, data: SailCastData, now: datetime, wanted: Issues
) -> set[str]:
    """Raise an issue for each sensor quiet for long; return their keys.

    A sensor that's missing or unavailable counts from when it last
    reported, as saved, since a restart sets its state's times afresh. A
    lightning sensor is left out: it's quiet until there's lightning.
    """
    sensors: dict[str, list[Spot]] = {}
    for spot in data.profiles.spots.values():
        for entity_id in spot.reading_sensors.values():
            sensors.setdefault(entity_id, []).append(spot)
    for entity_id, users in sensors.items():
        state = hass.states.get(entity_id)
        reported = (
            None
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            else state.last_reported
        )
        since = data.saved.heard_from(f"sensor:{entity_id}", reported, now)
        if now - since >= QUIET:
            wanted[f"quiet_sensor_{entity_id}"] = (
                "quiet_sensor",
                {"sensor": entity_id, "spots": _names(users)},
            )
    return {f"sensor:{entity_id}" for entity_id in sensors}


@callback
def async_clear_issues(hass: HomeAssistant, keep: Collection[str] = ()) -> None:
    """Clear SailCast's issues, except those to keep."""
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id not in keep:
            ir.async_delete_issue(hass, DOMAIN, issue_id)


def _label(users: list[Spot], key: str, station: str) -> str:
    """Return a station's ID with its name, as saved with a spot that uses it."""
    for spot in users:
        if name := spot.source_names.get(key):
            return f"{station} ({name})"
    return station


def _names(users: list[Spot]) -> str:
    return ", ".join(sorted(spot.name for spot in users))
