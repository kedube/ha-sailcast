"""WebSocket commands for the SailCast panel.

The panel reads computed results here rather than entity states, and is told
when they change. Settings use the same checks as the setup dialogs and save
to the same subentries, so Settings → Devices & services always shows the
same data. Only administrators can change them. Calendar events are added and
taken out with the requesting user's permissions, as Home Assistant's own
calendar commands do.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
import math
import re
from types import MappingProxyType
from typing import Any, Final

from homeassistant.auth.models import User
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import persistent_notification, websocket_api
from homeassistant.components.calendar import CalendarEntityFeature
from homeassistant.components.calendar.const import DATA_COMPONENT
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_RADIUS, WEEKDAYS
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.generated.languages import LANGUAGES
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.loader import IntegrationNotLoaded, async_get_loaded_integration
from homeassistant.util import dt as dt_util
import probatio

from . import ai, alerts as alert_sources, briefing, profiles, tides as tide_sources
from .const import (
    CONF_AHEAD,
    CONF_AI_TASK,
    CONF_AIRPORT,
    CONF_AUTO_CALENDAR,
    CONF_BOATS,
    CONF_BUOY,
    CONF_CALENDAR,
    CONF_COLDEST,
    CONF_COMFORT,
    CONF_CURRENT_STATION,
    CONF_DAYS,
    CONF_DEPTH,
    CONF_DRAFT,
    CONF_END,
    CONF_EXPOSED,
    CONF_FETCH,
    CONF_HOURS,
    CONF_IDEAL_HIGH,
    CONF_IDEAL_LOW,
    CONF_LENGTH,
    CONF_LIGHTS,
    CONF_MARINE_ZONE,
    CONF_MIN_SCORE,
    CONF_NOTES,
    CONF_OFFSHORE,
    CONF_RAIN,
    CONF_SENSORS,
    CONF_SIZE_CLASS,
    CONF_SKILL,
    CONF_SOURCE_NAMES,
    CONF_SOURCE_POINTS,
    CONF_SPOTS,
    CONF_START,
    CONF_TIDE_STATION,
    CONF_USER,
    CONF_WATER_TYPE,
    CONF_WORLDTIDES_KEY,
    DOMAIN,
    SIGNAL_UPDATED,
    SUBENTRY_BOAT,
    SUBENTRY_SAILOR,
    SUBENTRY_SPOT,
)
from .coordinator import SailCastConfigEntry, SailCastData
from .geo import DIRECTIONS
from .limits import BOAT_LIMITS, SKILL_WIND_LIMITS
from .planner import calendar_entity, supports
from .profiles import Spot
from .providers import ProviderError, Tides, ha_entity, photon
from .shoreline import DATA_SHORELINES, Shorelines
from .sources import async_suggest, suggested
from .storage import DATA_STORE, PREFERENCES, PlannedSail
from .week import measured, readings_now, week
from .wind import DATA_WIND, BudgetSpentError, TooSoonError, WindGrids, areas

# A sail added from the panel lasts at least an hour, and at most a day.
SHORTEST_SAIL: Final = timedelta(hours=1)
LONGEST_SAIL: Final = timedelta(days=1)
MAX_TITLE: Final = 80
BUDGET_SPENT: Final = (
    "Open-Meteo's free daily calls are nearly used up, so the wind map is back tomorrow"
)
# A date's own hours can be set up to a year ahead.
HOURS_AHEAD: Final = timedelta(days=366)
# Skipped days are only ever as far ahead as automatic adding reaches, and a
# list of them is a few days long.
SKIPPED_AHEAD: Final = timedelta(days=max(profiles.AHEAD_DAYS))
MAX_SKIPPED: Final = 14
# The longest preference, such as a calendar's entity ID.
MAX_PREFERENCE: Final = 255
# What a spot's sources look like, as the suggestions give them: a station's
# or buoy's code, a provider's own station or area after its prefix, or a
# provider asked about the pin itself.
_CODE: Final = r"[A-Za-z0-9]{1,16}"
_AFTER_PREFIX: Final = r"[^\s:]{1,100}"
SOURCE_IDS: Final = {
    CONF_TIDE_STATION: re.compile(
        "|".join(
            (
                _CODE,
                *(
                    f"{re.escape(prefix)}:{_AFTER_PREFIX}"
                    for prefix in (tide_sources.CHS, tide_sources.RWS)
                ),
                *(re.escape(source) for source in tide_sources.BY_POSITION),
            )
        )
    ),
    CONF_CURRENT_STATION: re.compile(rf"{_CODE}(_\d{{1,3}})?"),
    CONF_MARINE_ZONE: re.compile(
        "|".join(
            (
                _CODE,
                *(re.escape(source) for source in alert_sources.AT_PIN),
                rf"{re.escape(alert_sources.ECCC)}:[^\s/:]{{1,40}}(/[^/:]{{1,100}})?",
            )
        )
    ),
    CONF_BUOY: re.compile(_CODE),
    CONF_AIRPORT: re.compile(_CODE),
}


def _time_of_day(value: Any) -> str | None:
    """Accept a time such as "09:00" and keep it as "09:00:00"."""
    if value in (None, ""):
        return None
    parsed = dt_util.parse_time(str(value))
    if parsed is None:
        raise probatio.Invalid("Not a time of day")
    return parsed.strftime("%H:%M:%S")


def _language(value: Any) -> str | None:
    """Accept one of Home Assistant's languages; any other code becomes None.

    None stands for Home Assistant's own language, so the panel still works.
    """
    language = cv.string(value)
    return language if language in LANGUAGES else None


def _choices(options: Any) -> probatio.In:
    return probatio.In([str(option) for option in options])


SPOT_DATA: Final = probatio.Schema(
    {
        probatio.Required(CONF_LATITUDE): cv.latitude,
        probatio.Required(CONF_LONGITUDE): cv.longitude,
        probatio.Required(CONF_RADIUS): probatio.Coerce(float),
        probatio.Required(CONF_WATER_TYPE): _choices(profiles.WaterType),
        probatio.Optional(CONF_OFFSHORE, default=list): [_choices(DIRECTIONS)],
        probatio.Optional(CONF_EXPOSED, default=list): [_choices(DIRECTIONS)],
        probatio.Optional(CONF_TIDE_STATION, default=None): probatio.Maybe(cv.string),
        probatio.Optional(CONF_CURRENT_STATION, default=None): probatio.Maybe(
            cv.string
        ),
        probatio.Optional(CONF_MARINE_ZONE, default=None): probatio.Maybe(cv.string),
        probatio.Optional(CONF_BUOY, default=None): probatio.Maybe(cv.string),
        probatio.Optional(CONF_AIRPORT, default=None): probatio.Maybe(cv.string),
        probatio.Optional(CONF_SENSORS, default=dict): {cv.string: cv.entity_id},
        probatio.Optional(CONF_FETCH, default=None): probatio.Maybe(
            probatio.Coerce(float)
        ),
        probatio.Optional(CONF_SOURCE_NAMES, default=dict): {cv.string: cv.string},
        probatio.Optional(CONF_SOURCE_POINTS, default=dict): {
            cv.string: probatio.ExactSequence([cv.latitude, cv.longitude])
        },
        probatio.Optional(CONF_NOTES, default=""): str,
        probatio.Optional(CONF_DEPTH, default=None): probatio.Maybe(
            probatio.Coerce(float)
        ),
    }
)
BOAT_DATA: Final = probatio.Schema(
    {
        probatio.Required(CONF_SIZE_CLASS): _choices(profiles.SizeClass),
        probatio.Required(CONF_LENGTH): probatio.Coerce(float),
        probatio.Optional(CONF_LIGHTS, default=False): cv.boolean,
        probatio.Optional(CONF_DRAFT, default=None): probatio.Maybe(
            probatio.Coerce(float)
        ),
    }
)
COMFORT_DATA: Final = probatio.Schema(
    {
        probatio.Optional(CONF_IDEAL_LOW, default=None): probatio.Maybe(
            probatio.Coerce(float)
        ),
        probatio.Optional(CONF_IDEAL_HIGH, default=None): probatio.Maybe(
            probatio.Coerce(float)
        ),
        probatio.Optional(CONF_COLDEST, default=None): probatio.Maybe(
            probatio.Coerce(float)
        ),
        probatio.Optional(CONF_RAIN, default=profiles.RainTolerance.SOME.value): (
            _choices(profiles.RainTolerance)
        ),
    }
)
AUTO_CALENDAR_DATA: Final = probatio.Schema(
    {
        probatio.Required(CONF_CALENDAR): cv.entity_id,
        probatio.Required(CONF_DAYS): [_choices(WEEKDAYS)],
        probatio.Required(CONF_MIN_SCORE): probatio.Coerce(int),
        probatio.Required(CONF_AHEAD): probatio.Coerce(int),
        probatio.Required(CONF_SPOTS): [cv.string],
    }
)
# One stretch of a day's hours; a missing time means sunrise or sunset, or
# any hour with lights. A day can have several, and none is the whole day.
HOURS_DATA: Final = probatio.Schema(
    {
        probatio.Optional(CONF_START, default=None): _time_of_day,
        probatio.Optional(CONF_END, default=None): _time_of_day,
    }
)
SAILOR_DATA: Final = probatio.Schema(
    {
        probatio.Required(CONF_SKILL): _choices(profiles.Skill),
        probatio.Required(CONF_BOATS): [cv.string],
        # The hours on each day of the week they sail; the others they don't.
        probatio.Required(CONF_HOURS): {_choices(WEEKDAYS): [HOURS_DATA]},
        probatio.Optional(CONF_USER, default=None): probatio.Maybe(cv.string),
        probatio.Optional(CONF_COMFORT, default=dict): COMFORT_DATA,
        probatio.Optional(CONF_AUTO_CALENDAR, default=None): probatio.Maybe(
            AUTO_CALENDAR_DATA
        ),
    }
)
KINDS: Final = {
    SUBENTRY_SPOT: SPOT_DATA,
    SUBENTRY_BOAT: BOAT_DATA,
    SUBENTRY_SAILOR: SAILOR_DATA,
}


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    """Register the panel's commands."""
    for command in (
        ws_config,
        ws_forecast,
        ws_subscribe,
        ws_preferences_get,
        ws_preferences_set,
        ws_settings_save,
        ws_settings_delete,
        ws_settings_sources,
        ws_settings_shoreline,
        ws_settings_places,
        ws_calendar_add,
        ws_calendar_remove,
        ws_planned_list,
        ws_planned_skipped,
        ws_hours,
        ws_wind_grid,
        ws_wind_view,
        ws_briefing,
    ):
        websocket_api.async_register_command(hass, command)


def _data(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> SailCastData | None:
    """Return the loaded entry's data, or tell the panel SailCast isn't set up."""
    if entry := _entry(hass):
        return entry.runtime_data
    connection.send_error(
        msg["id"], websocket_api.ERR_NOT_FOUND, "SailCast isn't set up"
    )
    return None


def _entry(hass: HomeAssistant) -> SailCastConfigEntry | None:
    entries: list[SailCastConfigEntry] = hass.config_entries.async_loaded_entries(
        DOMAIN
    )
    return entries[0] if entries else None


@websocket_api.websocket_command({probatio.Required("type"): "sailcast/config"})
@websocket_api.async_response
async def ws_config(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the spots, boats, sailors, limits and calendars, and if AI is on."""
    if (data := _data(hass, connection, msg)) is None:
        return
    entry = _entry(hass)
    user = connection.user
    result: dict[str, Any] = data.profiles.as_dict() | {
        "limits": {
            size.value: {
                "wind": limits.wind,
                "gust": limits.gust,
                "wave": limits.wave,
                "ideal_wind": limits.ideal_wind,
            }
            for size, limits in BOAT_LIMITS.items()
        },
        "skills": {skill.value: limit for skill, limit in SKILL_WIND_LIMITS.items()},
        "calendars": _calendars(hass, user),
        "users": [],
        "ai": entry is not None and ai.enabled(hass, entry),
    }
    if user.is_admin:
        result["users"] = [
            {"id": person.id, "name": person.name}
            for person in await hass.auth.async_get_users()
            if not person.system_generated and person.is_active
        ]
    connection.send_result(msg["id"], result)


def _calendars(hass: HomeAssistant, user: User) -> list[dict[str, Any]]:
    """Return the calendars that accept new events and that the user can change."""
    if (component := hass.data.get(DATA_COMPONENT)) is None:
        return []
    registry = er.async_get(hass)
    calendars = []
    for entity in component.entities:
        if not supports(entity, CalendarEntityFeature.CREATE_EVENT):
            continue
        if not user.permissions.check_entity(entity.entity_id, POLICY_CONTROL):
            continue
        state = hass.states.get(entity.entity_id)
        entry = registry.async_get(entity.entity_id)
        platform = entry.platform if entry else entity.platform.platform_name
        try:
            via = async_get_loaded_integration(hass, platform).name
        except IntegrationNotLoaded:
            via = platform
        calendars.append(
            {
                "entity_id": entity.entity_id,
                "name": state.name if state else entity.entity_id,
                "via": via,
                "update": supports(entity, CalendarEntityFeature.UPDATE_EVENT),
                "delete": supports(entity, CalendarEntityFeature.DELETE_EVENT),
            }
        )
    return sorted(calendars, key=lambda calendar: calendar["name"].casefold())


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/forecast",
        probatio.Required("spot"): cv.string,
        probatio.Required("sailor"): cv.string,
        probatio.Optional("boat"): cv.string,
    }
)
@websocket_api.async_response
async def ws_forecast(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send a sailor's week at a spot in one of their boats, with planned sails."""
    if (data := _data(hass, connection, msg)) is None:
        return
    results = data.results.data
    outlook = results.outlook(msg["sailor"], msg["spot"])
    conditions = results.conditions.get(msg["spot"])
    if outlook is None or conditions is None or not outlook.boats:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "There's no forecast for that yet"
        )
        return
    boat = next(
        (item for item in outlook.boats if item.boat.id == msg.get("boat")),
        outlook.boats[0],
    )
    now = dt_util.utcnow()
    spot = outlook.spot
    fetched = data.sources.forecast.fetched
    sensors = (
        replace(
            ha_entity.read(hass, spot.reading_sensors),
            history=await ha_entity.async_history(hass, spot.reading_sensors, now),
        )
        if spot.reading_sensors
        else None
    )
    observations = data.sources.readings(spot, sensors)
    shoreline = conditions.shoreline
    result = week(outlook, boat, conditions, now) | {
        "fetched": fetched.isoformat() if fetched else None,
        "sources": {
            key: {"id": value, "name": spot.source_names.get(key)}
            if (value := getattr(spot, key))
            else None
            for key in (
                CONF_TIDE_STATION,
                CONF_CURRENT_STATION,
                CONF_MARINE_ZONE,
                CONF_BUOY,
                CONF_AIRPORT,
            )
        }
        | {CONF_SENSORS: dict(spot.sensors)},
        "tide": _tide_source(spot, conditions.tides),
        "warnings": _warning_source(data, spot),
        "readings": readings_now(observations, now),
        "measured": measured(observations, now),
        "accuracy": accuracy.as_dict()
        if (accuracy := (data.sources.accuracy.data or {}).get(spot.id))
        else None,
        "adjustments": [item.as_dict() for item in conditions.adjustments],
        "shoreline": {
            "on_water": shoreline.on_water,
            "measured": shoreline.measured.isoformat(),
        }
        if shoreline
        else None,
        "planned": [
            _planned(hass, data, sail)
            for sail in data.planner.store.planned
            if sail.sailor == outlook.sailor.id and sail.end > now
        ],
    }
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/briefing",
        probatio.Required("sailor"): cv.string,
        probatio.Required("language"): _language,
        # Write a new one if the kept one isn't current. Without it, the kept
        # one is sent as it is, which is how open panels follow updates.
        probatio.Optional("write", default=False): cv.boolean,
    }
)
@websocket_api.async_response
async def ws_briefing(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send a sailor's AI briefing, writing one as the user if asked to.

    The answer is None when there's no briefing and none was asked for. A
    language Home Assistant doesn't have gets Home Assistant's own.
    """
    if (data := _data(hass, connection, msg)) is None:
        return
    entry = _entry(hass)
    if entry is None or not ai.enabled(hass, entry):
        connection.send_error(msg["id"], "ai_off", "The AI briefing is turned off")
        return
    if (sailor := data.profiles.sailors.get(msg["sailor"])) is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "There's no such sailor"
        )
        return
    now = dt_util.utcnow()
    weeks = ai.boat_weeks(data.results.data, sailor, now)
    found = briefing.facts(weeks, now)
    language = msg["language"] or hass.config.language
    key = (sailor.id, language)
    kept = data.briefings.get(key)
    if not msg["write"] or (kept and kept.current(found)):
        connection.send_result(msg["id"], kept.as_dict(found) if kept else None)
        return
    week_data, windows = ai.week_data(hass, weeks, sailor, now)
    if not week_data["days"]:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "There's nothing to brief yet"
        )
        return
    try:
        written = await data.briefings.async_write(
            hass,
            key,
            found,
            briefing.instructions(week_data, sailor, language),
            windows=windows,
            dates={day["date"] for day in week_data["days"]},
            entity_id=entry.options.get(CONF_AI_TASK),
            context=connection.context(msg),
        )
    except ai.BadAnswerError as err:
        code, message = "bad_answer", str(err)
    except TimeoutError:
        code, message = "ai_failed", "The AI didn't answer in time"
    except HomeAssistantError as err:
        code, message = "ai_failed", str(err)
    else:
        connection.send_result(msg["id"], written.as_dict(found))
        return
    connection.send_error(msg["id"], code, message)


def _acts_for(
    connection: websocket_api.ActiveConnection, sailor: profiles.Sailor | None
) -> bool:
    """Return whether the user can change a sailor's plans and hours.

    Administrators can change anyone's, and other users only those of the
    sailor linked to them.
    """
    user = connection.user
    return user.is_admin or (sailor is not None and sailor.user == user.id)


def _warning_source(data: SailCastData, spot: Spot) -> dict[str, Any] | None:
    """Return who a spot's warnings come from, and for MeteoAlarm, which services."""
    if not spot.marine_zone:
        return None
    kept = alert_sources.key(spot) or ""
    place = data.sources.alerts.places.get(kept)
    return {
        "provider": alert_sources.provider(spot.marine_zone),
        "at_pin": spot.marine_zone in alert_sources.AT_PIN,
        "services": list(place.services) if place else [],
    }


def _tide_source(spot: Spot, found: Tides | None) -> dict[str, Any] | None:
    """Return who a spot's tides come from, their datum, and any notice to show."""
    if not spot.tide_station:
        return None
    return {
        "provider": tide_sources.provider(spot.tide_station),
        "datum": found.datum if found else None,
        "station": found.name if found else None,
        "notice": found.notice if found else None,
    }


def _planned(
    hass: HomeAssistant, data: SailCastData, sail: PlannedSail
) -> dict[str, Any]:
    """Return a planned sail with its forecast now, for the panel."""
    entity = calendar_entity(hass, sail.calendar)
    return sail.as_dict() | {
        "status": data.planner.status(sail).as_dict(),
        "can_delete": bool(
            entity and sail.uid and supports(entity, CalendarEntityFeature.DELETE_EVENT)
        ),
    }


@websocket_api.websocket_command({probatio.Required("type"): "sailcast/subscribe"})
@callback
def ws_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Tell the panel whenever results, planned sails or settings change."""

    @callback
    def forward() -> None:
        connection.send_message(
            websocket_api.event_message(
                msg["id"], {"updated": dt_util.utcnow().isoformat()}
            )
        )

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(
        hass, SIGNAL_UPDATED, forward
    )
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {probatio.Required("type"): "sailcast/preferences/get"}
)
@callback
def ws_preferences_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the user's preferences, starting from their linked sailor."""
    preferences = hass.data[DATA_STORE].preferences(connection.user.id)
    if "sailor" not in preferences and (entry := _entry(hass)):
        sailors = entry.runtime_data.profiles.sailors.values()
        if linked := next(
            (sailor for sailor in sailors if sailor.user == connection.user.id), None
        ):
            preferences["sailor"] = linked.id
    connection.send_result(msg["id"], preferences)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/preferences/set",
        # Only the preferences there are, each a short text.
        **{
            probatio.Optional(key): probatio.Maybe(
                probatio.All(cv.string, probatio.Length(max=MAX_PREFERENCE))
            )
            for key in PREFERENCES
        },
    }
)
@callback
def ws_preferences_set(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change some of the user's preferences."""
    changes: dict[str, str | None] = {
        key: msg[key] for key in PREFERENCES if key in msg
    }
    connection.send_result(
        msg["id"], hass.data[DATA_STORE].set_preferences(connection.user.id, changes)
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/settings/save",
        probatio.Required("kind"): probatio.In(list(KINDS)),
        probatio.Optional("profile"): cv.string,
        probatio.Required("name"): cv.string,
        probatio.Required("data"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_settings_save(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Add or change a spot, boat or sailor.

    Problems a person can fix come back as {"errors": {field: key}}, with the
    same keys as the setup dialogs.
    """
    entry = _entry(hass)
    if entry is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "SailCast isn't set up"
        )
        return
    kind, name = msg["kind"], msg["name"].strip()
    subentry = None
    if "profile" in msg:
        subentry = entry.subentries.get(msg["profile"])
        if subentry is None or subentry.subentry_type != kind:
            connection.send_error(
                msg["id"], websocket_api.ERR_NOT_FOUND, f"There's no such {kind}"
            )
            return
    try:
        data = KINDS[kind](msg["data"])
    except probatio.Invalid as err:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
        return
    errors = await _async_check(hass, entry, kind, name, data, editing=subentry)
    if errors:
        connection.send_result(msg["id"], {"errors": errors})
        return
    if subentry is None:
        subentry = ConfigSubentry(
            data=MappingProxyType(data), subentry_type=kind, title=name, unique_id=None
        )
        hass.config_entries.async_add_subentry(entry, subentry)
    else:
        hass.config_entries.async_update_subentry(
            entry, subentry, title=name, data=data
        )
    connection.send_result(msg["id"], {"profile": subentry.subentry_id})


async def _async_check(
    hass: HomeAssistant,
    entry: SailCastConfigEntry,
    kind: str,
    name: str,
    data: dict[str, Any],
    *,
    editing: ConfigSubentry | None,
) -> dict[str, str]:
    """Return what's wrong with a profile, by field, as the setup dialogs do."""
    subentries = entry.subentries.values()
    others = [
        subentry.title
        for subentry in subentries
        if subentry.subentry_type == kind
        and (editing is None or subentry.subentry_id != editing.subentry_id)
    ]
    errors: dict[str, str] = {}
    if error := profiles.check_name(name, others):
        errors["name"] = error
    if kind == SUBENTRY_SPOT:
        data[CONF_NOTES] = data[CONF_NOTES].strip()
        errors.update(profiles.check_spot(data))
        errors.update(_check_sources(data))
        for key in (CONF_OFFSHORE, CONF_EXPOSED):
            data[key] = profiles.in_order(data[key], DIRECTIONS)
        return errors
    if kind == SUBENTRY_BOAT:
        errors.update(profiles.check_boat(data))
        return errors
    boats = {s.subentry_id for s in subentries if s.subentry_type == SUBENTRY_BOAT}
    spots = {s.subentry_id for s in subentries if s.subentry_type == SUBENTRY_SPOT}
    # Saved as the setup dialogs save it: the days, and the hours on each,
    # earliest first.
    data[CONF_DAYS] = profiles.in_order(data[CONF_HOURS], WEEKDAYS)
    data[CONF_HOURS] = {
        day: profiles.hours_data(profiles.day_hours(data[CONF_HOURS][day]))
        for day in data[CONF_DAYS]
    }
    data[CONF_BOATS] = list(dict.fromkeys(data[CONF_BOATS]))
    errors.update(profiles.check_sailor(data, boats, spots))
    if (user := data.get(CONF_USER)) and await hass.auth.async_get_user(user) is None:
        errors[CONF_USER] = "unknown_user"
    if auto := data.get(CONF_AUTO_CALENDAR):
        auto[CONF_DAYS] = profiles.in_order(auto[CONF_DAYS], WEEKDAYS)
        entity = calendar_entity(hass, auto[CONF_CALENDAR])
        if entity is None or not supports(entity, CalendarEntityFeature.CREATE_EVENT):
            errors[CONF_CALENDAR] = "calendar_read_only"
    return errors


def _check_sources(data: dict[str, Any]) -> dict[str, str]:
    """Return the sources that don't look like any the suggestions give.

    One that doesn't, such as a tide station with an unknown prefix, would
    stop the predictions for every spot.
    """
    return {
        key: "invalid_source"
        for key, pattern in SOURCE_IDS.items()
        if (value := data.get(key)) is not None and not pattern.fullmatch(value)
    }


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/settings/delete",
        probatio.Required("kind"): probatio.In(list(KINDS)),
        probatio.Required("profile"): cv.string,
    }
)
@websocket_api.require_admin
@callback
def ws_settings_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Remove a spot, boat or sailor.

    A boat that's some sailor's only boat stays, so every sailor keeps one.
    A removed sailor's planned sails are no longer watched; their events stay
    in the calendars.
    """
    entry = _entry(hass)
    subentry = entry.subentries.get(msg["profile"]) if entry else None
    if entry is None or subentry is None or subentry.subentry_type != msg["kind"]:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Not found")
        return
    if msg["kind"] == SUBENTRY_BOAT:
        for sailor in entry.runtime_data.profiles.sailors.values():
            if sailor.boats == (subentry.subentry_id,):
                connection.send_result(
                    msg["id"],
                    {"errors": {"base": "boat_in_use"}, "sailor": sailor.name},
                )
                return
    if msg["kind"] == SUBENTRY_SAILOR:
        # Their sails' warnings go too, as when a sail is taken out.
        for sail in hass.data[DATA_STORE].forget_sailor(subentry.subentry_id):
            persistent_notification.async_dismiss(hass, f"{DOMAIN}_{sail.id}")
    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    connection.send_result(msg["id"], {"profile": subentry.subentry_id})


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/settings/sources",
        probatio.Required(CONF_LATITUDE): cv.latitude,
        probatio.Required(CONF_LONGITUDE): cv.longitude,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_settings_sources(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the stations, warning zones, buoys and airports near a pin."""
    entry = _entry(hass)
    found = await async_suggest(
        hass,
        msg[CONF_LATITUDE],
        msg[CONF_LONGITUDE],
        worldtides=bool(entry and entry.options.get(CONF_WORLDTIDES_KEY)),
    )
    choices = {
        CONF_TIDE_STATION: found.tide,
        CONF_CURRENT_STATION: found.current,
        CONF_MARINE_ZONE: found.zones,
        CONF_BUOY: found.buoys,
        CONF_AIRPORT: found.airports,
    }
    connection.send_result(
        msg["id"],
        {
            key: [
                {
                    "id": choice.id,
                    "name": choice.name,
                    "code": choice.code,
                    "distance": choice.distance_km,
                    "latitude": choice.latitude,
                    "longitude": choice.longitude,
                }
                for choice in options
            ]
            for key, options in choices.items()
        }
        | {
            "suggested": {
                key: suggested(key, options) for key, options in choices.items()
            },
            "failed": found.failed,
        },
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/settings/places",
        probatio.Required("query"): probatio.All(
            cv.string, probatio.Length(min=2, max=200)
        ),
        probatio.Required(CONF_LATITUDE): cv.latitude,
        probatio.Required(CONF_LONGITUDE): cv.longitude,
        probatio.Optional("language", default="en"): cv.string,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_settings_places(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the places that match a name, for the spot editor; nearest the pin first."""
    try:
        places = await photon.async_search(
            async_get_clientsession(hass),
            msg["query"],
            latitude=msg[CONF_LATITUDE],
            longitude=msg[CONF_LONGITUDE],
            language=msg["language"],
        )
    except ProviderError as err:
        connection.send_error(msg["id"], "unavailable", str(err))
        return
    connection.send_result(msg["id"], [place.as_dict() for place in places])


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/settings/shoreline",
        probatio.Required(CONF_LATITUDE): cv.latitude,
        probatio.Required(CONF_LONGITUDE): cv.longitude,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_settings_shoreline(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send whether a pin is on water, and how far the water reaches each way.

    Measuring a new pin takes a few seconds, the first time.
    """
    shorelines = hass.data.setdefault(DATA_SHORELINES, Shorelines(hass))
    try:
        shoreline = await shorelines.async_measure(
            msg[CONF_LATITUDE], msg[CONF_LONGITUDE]
        )
    except ProviderError as err:
        connection.send_error(msg["id"], "unavailable", str(err))
        return
    connection.send_result(
        msg["id"], shoreline.as_dict() | {"exposed": list(shoreline.exposed)}
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/calendar/add",
        probatio.Required("spot"): cv.string,
        probatio.Required("sailor"): cv.string,
        probatio.Required("boat"): cv.string,
        probatio.Required("calendar"): cv.entity_id,
        probatio.Required("start"): cv.datetime,
        probatio.Required("end"): cv.datetime,
        probatio.Required("title"): cv.string,
        probatio.Optional("watch", default=True): cv.boolean,
        # The panel's language, for the event's description.
        probatio.Optional("language"): _language,
    }
)
@websocket_api.async_response
async def ws_calendar_add(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Add a sailing window to one of the user's calendars.

    As with a sailor's hours, administrators can plan sails for any sailor,
    and other users for the sailor the panel opens on for them.
    """
    if (data := _data(hass, connection, msg)) is None:
        return
    if not connection.user.permissions.check_entity(msg["calendar"], POLICY_CONTROL):
        raise Unauthorized(entity_id=msg["calendar"])
    found = data.profiles
    sailor = found.sailors.get(msg["sailor"])
    if (
        msg["spot"] not in found.spots
        or sailor is None
        or msg["boat"] not in sailor.boats
    ):
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Unknown spot, sailor or boat"
        )
        return
    if not _acts_for(connection, sailor):
        raise Unauthorized
    start, end = (
        dt_util.as_utc(dt_util.as_local(msg[key])) for key in ("start", "end")
    )
    title = msg["title"].strip()[:MAX_TITLE]
    if not title or not SHORTEST_SAIL <= end - start <= LONGEST_SAIL:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            "A sail needs a title and lasts from an hour to a day",
        )
        return
    try:
        sail = await data.planner.async_add(
            sailor=sailor.id,
            boat=msg["boat"],
            spot=msg["spot"],
            calendar=msg["calendar"],
            start=start,
            end=end,
            title=title,
            watch=msg["watch"],
            user=connection.user.id,
            language=msg.get("language"),
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], _planned(hass, data, sail))


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/calendar/remove",
        probatio.Required("planned"): cv.string,
    }
)
@websocket_api.async_response
async def ws_calendar_remove(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Take a planned sail out of its calendar, or just stop watching it.

    Only someone who could have planned it can: an administrator, or the
    sailor's own user, who also needs to be able to change the calendar.
    """
    if (data := _data(hass, connection, msg)) is None:
        return
    sail = data.planner.store.get(msg["planned"])
    if sail is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Not found")
        return
    if not connection.user.permissions.check_entity(sail.calendar, POLICY_CONTROL):
        raise Unauthorized(entity_id=sail.calendar)
    if not _acts_for(connection, data.profiles.sailors.get(sail.sailor)):
        raise Unauthorized
    deleted = await data.planner.async_remove(sail)
    connection.send_result(msg["id"], {"deleted": deleted})


@websocket_api.websocket_command({probatio.Required("type"): "sailcast/planned/list"})
@callback
def ws_planned_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send every planned sail still to come, and the days taken out."""
    if (data := _data(hass, connection, msg)) is None:
        return
    now = dt_util.utcnow()
    store = data.planner.store
    connection.send_result(
        msg["id"],
        {
            "planned": [
                _planned(hass, data, sail) for sail in store.planned if sail.end > now
            ],
            "skipped": {
                sailor: sorted(day.isoformat() for day in store.skipped(sailor))
                for sailor in data.profiles.sailors
            },
        },
    )


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/planned/skipped",
        probatio.Required("sailor"): cv.string,
        probatio.Required("days"): probatio.All(
            [cv.date], probatio.Length(max=MAX_SKIPPED)
        ),
    }
)
@callback
def ws_planned_skipped(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Set the days a sailor took out, so the others can be added again.

    Administrators can set any sailor's. Other users can put back days the
    sailor linked to them took out, as they can take days out. Days that
    have passed are dropped, and none can be further ahead than automatic
    adding reaches.
    """
    if (data := _data(hass, connection, msg)) is None:
        return
    sailor = data.profiles.sailors.get(msg["sailor"])
    if sailor is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Unknown sailor")
        return
    if not _acts_for(connection, sailor):
        raise Unauthorized
    store = data.planner.store
    today = dt_util.now().date()
    days: set[date] = {day for day in msg["days"] if day >= today}
    if any(day > today + SKIPPED_AHEAD for day in days):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            "Automatic adding doesn't reach that far ahead",
        )
        return
    if not connection.user.is_admin and not days <= store.skipped(sailor.id):
        raise Unauthorized
    store.set_skipped(sailor.id, days)
    entry = _entry(hass)
    if entry is not None:
        entry.async_create_background_task(
            hass, data.planner.async_sync(), "sailcast planned sails"
        )
    connection.send_result(msg["id"], sorted(day.isoformat() for day in days))


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/hours",
        probatio.Required("sailor"): cv.string,
        probatio.Required("date"): cv.date,
        # "usual" goes back to the sailor's hours on that day of the week and
        # "off" is not sailing. Otherwise the day's stretches of hours: one
        # without times, or none, is the whole day.
        probatio.Required(CONF_HOURS): probatio.Any("usual", "off", [HOURS_DATA]),
    }
)
@callback
def ws_hours(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Set a sailor's hours for one date, such as a day off, or undo it.

    Administrators can change any sailor's, and other users the sailor the
    panel opens on for them. A date that has passed can't be changed, nor
    one more than a year ahead.
    """
    if (data := _data(hass, connection, msg)) is None:
        return
    sailor = data.profiles.sailors.get(msg["sailor"])
    if sailor is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Unknown sailor")
        return
    if not _acts_for(connection, sailor):
        raise Unauthorized
    day: date = msg["date"]
    today = dt_util.now().date()
    if day < today:
        connection.send_error(
            msg["id"], websocket_api.ERR_INVALID_FORMAT, "That date has passed"
        )
        return
    if day > today + HOURS_AHEAD:
        connection.send_error(
            msg["id"], websocket_api.ERR_INVALID_FORMAT, "That date is too far ahead"
        )
        return
    store = hass.data[DATA_STORE]
    hours = msg[CONF_HOURS]
    if hours == "usual":
        store.clear_hours(sailor.id, day)
    elif hours == "off":
        store.set_hours(sailor.id, day, None)
    else:
        stretches = profiles.day_hours(hours)
        if error := profiles.check_day(stretches):
            connection.send_result(msg["id"], {"errors": {CONF_HOURS: error}})
            return
        store.set_hours(sailor.id, day, stretches)
    entry = _entry(hass)
    if entry is not None:
        entry.async_create_background_task(
            hass, data.results.async_request_refresh(), "sailcast results"
        )
    connection.send_result(msg["id"], {"date": day.isoformat()})


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/wind_grid",
        probatio.Required("spot"): cv.string,
    }
)
@websocket_api.async_response
async def ws_wind_grid(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the wind map's grid for a spot, and the other spots it covers."""
    if (data := _data(hass, connection, msg)) is None:
        return
    spots = data.profiles.spots
    if msg["spot"] not in spots:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Unknown spot")
        return
    area = areas(spots.values())[msg["spot"]]
    grids = hass.data.setdefault(DATA_WIND, WindGrids())
    try:
        grid, stale = await grids.async_get(
            async_get_clientsession(hass), area, data.budget
        )
    except BudgetSpentError:
        connection.send_error(msg["id"], "budget", BUDGET_SPENT)
        return
    except TooSoonError as err:
        connection.send_error(msg["id"], "busy", str(err))
        return
    except ProviderError as err:
        connection.send_error(msg["id"], "unavailable", str(err))
        return
    connection.send_result(msg["id"], grid.as_dict(dt_util.utcnow(), stale=stale))


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "sailcast/wind_view",
        probatio.Required("south"): cv.latitude,
        probatio.Required("west"): probatio.All(
            probatio.Coerce(float), probatio.Range(min=-540, max=540)
        ),
        probatio.Required("north"): cv.latitude,
        probatio.Required("east"): probatio.All(
            probatio.Coerce(float), probatio.Range(min=-540, max=540)
        ),
        probatio.Optional("have"): cv.string,
    }
)
@websocket_api.async_response
async def ws_wind_view(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the wind over what the wind map shows.

    `grid` is None when the map's own grid (`have`) still serves, or when none
    can be had yet; then `retry` says in how many seconds to ask again.
    """
    if (data := _data(hass, connection, msg)) is None:
        return
    view = (msg["south"], msg["west"], msg["north"], msg["east"])
    if not (view[0] < view[2] and view[1] < view[3]):
        connection.send_error(
            msg["id"], websocket_api.ERR_INVALID_FORMAT, "The view has no area"
        )
        return
    grids = hass.data.setdefault(DATA_WIND, WindGrids())
    try:
        grid, stale, retry = await grids.async_get_view(
            async_get_clientsession(hass),
            view,
            data.profiles.spots.values(),
            data.budget,
        )
    except BudgetSpentError:
        connection.send_error(msg["id"], "budget", BUDGET_SPENT)
        return
    except ProviderError as err:
        connection.send_error(msg["id"], "unavailable", str(err))
        return
    connection.send_result(
        msg["id"],
        {
            "grid": None
            if grid is None or grid.id == msg.get("have")
            else grid.as_dict(dt_util.utcnow(), stale=stale),
            "retry": None if retry is None else math.ceil(retry),
        },
    )
