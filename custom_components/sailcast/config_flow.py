"""Set up SailCast and add its spots, boats and sailors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from typing import Any

from homeassistant.components.calendar import CalendarEntityFeature
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    WEEKDAYS,
    UnitOfLength,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    EntityWithDeviceFilterSelectorConfig,
    LocationSelector,
    LocationSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    ObjectSelector,
    ObjectSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util.unit_conversion import DistanceConverter, TemperatureConverter
import probatio

from . import ai, profiles
from .const import (
    CONF_AHEAD,
    CONF_AI_SUMMARY,
    CONF_AI_TASK,
    CONF_AIRPORT,
    CONF_AUTO_CALENDAR,
    CONF_AUTO_DAYS,
    CONF_AUTO_SPOTS,
    CONF_BOATS,
    CONF_BUOY,
    CONF_CALENDAR,
    CONF_COLDEST,
    CONF_COMFORT,
    CONF_CURRENT_STATION,
    CONF_DAYS,
    CONF_DEFAULT_BOAT,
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
    CONF_OTHER_BOATS,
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
    CURRENT_MODEL,
    DOMAIN,
    NAME,
    SUBENTRY_BOAT,
    SUBENTRY_SAILOR,
    SUBENTRY_SPOT,
)
from .geo import DIRECTIONS
from .planner import calendar_entity, supports
from .sources import Choice, async_suggest, suggested

# The "no source" choice in the sources step.
NONE = "none"
# The options dialog's sections.
SECTION_KEYS = "keys"
SECTION_AI = "ai"
SOURCES = (
    CONF_TIDE_STATION,
    CONF_CURRENT_STATION,
    CONF_MARINE_ZONE,
    CONF_BUOY,
    CONF_AIRPORT,
)
# Sources whose position is kept, for the forecast where they are.
PLACED = (CONF_BUOY, CONF_AIRPORT)
# The sailor form's sections, with the fields whose errors show above them.
SECTION_FIELDS = {
    CONF_COMFORT: (CONF_IDEAL_LOW, CONF_IDEAL_HIGH, CONF_COLDEST),
    CONF_AUTO_CALENDAR: (
        CONF_CALENDAR,
        CONF_AUTO_DAYS,
        CONF_AUTO_SPOTS,
        CONF_MIN_SCORE,
        CONF_AHEAD,
    ),
}
SENSOR_CLASSES = {
    "wind": SensorDeviceClass.WIND_SPEED,
    "gust": SensorDeviceClass.WIND_SPEED,
    "wind_direction": SensorDeviceClass.WIND_DIRECTION,
    "temperature": SensorDeviceClass.TEMPERATURE,
    "water_temperature": SensorDeviceClass.TEMPERATURE,
    # The distance to the latest lightning strike.
    "lightning": SensorDeviceClass.DISTANCE,
}


class SailCastConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up SailCast. One entry holds every spot, boat and sailor."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the safety note, then create the entry."""
        if user_input is not None:
            return self.async_create_entry(title=NAME, data={})
        return self.async_show_form(step_id="user")

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the kinds of profile SailCast holds."""
        return {
            SUBENTRY_SPOT: SpotFlow,
            SUBENTRY_BOAT: BoatFlow,
            SUBENTRY_SAILOR: SailorFlow,
        }

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options: API keys for providers that need one."""
        return SailCastOptionsFlow()


def _options_schema() -> probatio.Schema:
    """Return the options form: API keys, then the AI briefing."""
    keys = {
        probatio.Optional(CONF_WORLDTIDES_KEY): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
    ai_briefing = {
        probatio.Optional(CONF_AI_SUMMARY, default=False): BooleanSelector(),
        probatio.Optional(CONF_AI_TASK): EntitySelector(
            EntitySelectorConfig(
                filter=EntityWithDeviceFilterSelectorConfig(
                    domain=ai.AI_TASK,
                    supported_features=["ai_task.AITaskEntityFeature.GENERATE_DATA"],
                )
            )
        ),
    }
    return probatio.Schema(
        {
            probatio.Required(SECTION_KEYS): section(probatio.Schema(keys)),
            probatio.Required(SECTION_AI): section(probatio.Schema(ai_briefing)),
        }
    )


class SailCastOptionsFlow(OptionsFlow):
    """Set API keys for optional providers and the AI briefing. Saving reloads."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the keys and the AI briefing. An empty key field removes a key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            options: dict[str, Any] = {
                key: value.strip()
                for key, value in user_input.get(SECTION_KEYS, {}).items()
                if value and value.strip()
            }
            ai_options = user_input.get(SECTION_AI, {})
            if ai_options.get(CONF_AI_SUMMARY):
                task = ai_options.get(CONF_AI_TASK) or None
                options[CONF_AI_SUMMARY] = True
                if task:
                    options[CONF_AI_TASK] = task
                if error := ai.problem(self.hass, task):
                    errors["base"] = error
            if not errors:
                return self.async_create_entry(data=options)
        current = self.config_entry.options
        if user_input is None:
            user_input = {
                SECTION_KEYS: {
                    key: current[key]
                    for key in (CONF_WORLDTIDES_KEY,)
                    if key in current
                },
                SECTION_AI: {
                    key: current[key]
                    for key in (CONF_AI_SUMMARY, CONF_AI_TASK)
                    if key in current
                },
            }
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _options_schema(),
                user_input,
            ),
            errors=errors,
        )


class ProfileFlow(ConfigSubentryFlow, ABC):
    """Add or edit a profile. Each kind of profile defines its own form.

    `_placeholders` fill in the form's texts and error messages, such as the
    day an error is on.
    """

    _placeholders: dict[str, str]

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a profile."""
        return await self._async_step_profile("user", user_input, None)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit a profile."""
        return await self._async_step_profile(
            "reconfigure", user_input, self._get_reconfigure_subentry()
        )

    async def _async_step_profile(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        subentry: ConfigSubentry | None,
    ) -> SubentryFlowResult:
        if reason := self._abort_reason():
            return self.async_abort(reason=reason)
        await self._async_prepare()
        self._placeholders = {}
        errors: dict[str, str] = {}
        if user_input is not None:
            name = user_input[CONF_NAME].strip()
            data = self._to_data(user_input)
            if error := profiles.check_name(name, self._names_in_use(subentry)):
                errors[CONF_NAME] = error
            errors.update(self._check(data))
            if not errors:
                return await self._async_done(name, data, subentry)
        elif subentry is not None:
            user_input = self._to_form(subentry)
        else:
            user_input = self._defaults()
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(self._schema(), user_input),
            errors=errors,
            description_placeholders=self._placeholders,
        )

    async def _async_done(
        self, name: str, data: dict[str, Any], subentry: ConfigSubentry | None
    ) -> SubentryFlowResult:
        """Finish once the form is valid. Spots have another step."""
        return self._save(name, data, subentry)

    @callback
    def _save(
        self, name: str, data: dict[str, Any], subentry: ConfigSubentry | None
    ) -> SubentryFlowResult:
        """Add the profile, or save the changes to it."""
        if subentry is None:
            return self.async_create_entry(title=name, data=data)
        return self.async_update_and_abort(
            self._get_entry(), subentry, title=name, data=data
        )

    def _subentries(self, subentry_type: str) -> list[ConfigSubentry]:
        return [
            subentry
            for subentry in self._get_entry().subentries.values()
            if subentry.subentry_type == subentry_type
        ]

    def _names_in_use(self, editing: ConfigSubentry | None) -> list[str]:
        """Return the names of the other profiles of this kind."""
        return [
            subentry.title
            for subentry in self._subentries(self._subentry_type)
            if editing is None or subentry.subentry_id != editing.subentry_id
        ]

    def _abort_reason(self) -> str | None:
        """Return why the form can't be shown, if it can't."""
        return None

    async def _async_prepare(self) -> None:
        """Look up anything the form needs."""

    def _defaults(self) -> dict[str, Any]:
        """Return suggested values for a new profile."""
        return {}

    @abstractmethod
    def _schema(self) -> probatio.Schema:
        """Return the form."""

    @abstractmethod
    def _to_data(self, user_input: Mapping[str, Any]) -> dict[str, Any]:
        """Turn the form's values into the subentry's data."""

    @abstractmethod
    def _to_form(self, subentry: ConfigSubentry) -> dict[str, Any]:
        """Turn a subentry back into the form's values."""

    @abstractmethod
    def _check(self, data: Mapping[str, Any]) -> dict[str, str]:
        """Return errors in the data, by form field."""


class SpotFlow(ProfileFlow):
    """Add or edit a spot, then pick its data sources."""

    _pending: tuple[str, dict[str, Any], ConfigSubentry | None]
    # The names and positions of the sources shown, by source and ID.
    _names: dict[str, dict[str, str]]
    _points: dict[str, dict[str, list[float]]]

    async def _async_done(
        self, name: str, data: dict[str, Any], subentry: ConfigSubentry | None
    ) -> SubentryFlowResult:
        self._pending = (name, data, subentry)
        self._names = {}
        self._points = {}
        return await self.async_step_sources()

    async def async_step_sources(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the stations, marine zone, buoy, airport and your own sensors.

        SailCast suggests the nearest of each; None is always a choice.
        """
        name, data, subentry = self._pending
        saved = dict(subentry.data) if subentry else {}
        if user_input is not None:
            sources = {
                key: None if user_input.get(key, NONE) == NONE else user_input[key]
                for key in SOURCES
            }
            return self._save(
                name,
                data
                | sources
                | {
                    CONF_SOURCE_NAMES: self._chosen_names(sources, saved),
                    CONF_SOURCE_POINTS: self._chosen_points(sources, saved),
                    CONF_SENSORS: {
                        key: entity_id
                        for key, entity_id in (
                            user_input.get(CONF_SENSORS) or {}
                        ).items()
                        if entity_id
                    },
                },
                subentry,
            )
        suggestions = await async_suggest(
            self.hass,
            data[CONF_LATITUDE],
            data[CONF_LONGITUDE],
            worldtides=bool(self._get_entry().options.get(CONF_WORLDTIDES_KEY)),
        )
        current = suggestions.current
        if data[CONF_WATER_TYPE] not in profiles.OPEN_WATER:
            # The ocean model has no currents on rivers and lakes.
            current = [choice for choice in current if choice.id != CURRENT_MODEL]
            if saved.get(CONF_CURRENT_STATION) == CURRENT_MODEL:
                saved[CONF_CURRENT_STATION] = None
        choices = {
            CONF_TIDE_STATION: suggestions.tide,
            CONF_CURRENT_STATION: current,
            CONF_MARINE_ZONE: suggestions.zones,
            CONF_BUOY: suggestions.buoys,
            CONF_AIRPORT: suggestions.airports,
        }
        self._names = {
            key: {choice.id: choice.name for choice in found}
            for key, found in choices.items()
        }
        self._points = {
            key: {
                choice.id: [choice.latitude, choice.longitude]
                for choice in choices[key]
                if choice.latitude is not None and choice.longitude is not None
            }
            for key in PLACED
        }
        schema: dict[probatio.Marker, Any] = {}
        values: dict[str, Any] = {}
        for key, found in choices.items():
            options = [SelectOptionDict(value=NONE, label="None")] + [
                SelectOptionDict(value=choice.id, label=self._label(key, choice))
                for choice in found
            ]
            chosen = saved.get(key)
            if chosen and chosen not in {choice.id for choice in found}:
                options.append(SelectOptionDict(value=chosen, label=chosen))
            schema[probatio.Required(key)] = SelectSelector(
                SelectSelectorConfig(
                    options=options,
                    translation_key="source",
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
            if key in saved:
                values[key] = chosen or NONE
            else:
                values[key] = suggested(key, found) or NONE
        schema[probatio.Required(CONF_SENSORS)] = section(
            probatio.Schema(
                {
                    probatio.Optional(key): EntitySelector(
                        EntitySelectorConfig(domain="sensor", device_class=device_class)
                    )
                    for key, device_class in SENSOR_CLASSES.items()
                }
            ),
            {"collapsed": True},
        )
        values[CONF_SENSORS] = dict(saved.get(CONF_SENSORS) or {})
        return self.async_show_form(
            step_id="sources",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(schema), values
            ),
            errors={"base": "suggestions_unavailable"} if suggestions.failed else {},
        )

    def _chosen_names(
        self, sources: dict[str, str | None], saved: dict[str, Any]
    ) -> dict[str, str]:
        """Return each chosen source's name, or the one saved with it."""
        known = dict(saved.get(CONF_SOURCE_NAMES) or {})
        names = {}
        for key, value in sources.items():
            source_name = self._names.get(key, {}).get(value or "")
            if value and value == saved.get(key):
                source_name = source_name or known.get(key)
            if source_name:
                names[key] = source_name
        return names

    def _chosen_points(
        self, sources: dict[str, str | None], saved: dict[str, Any]
    ) -> dict[str, list[float]]:
        """Return the chosen buoy's and airport's positions, or the saved ones."""
        known = dict(saved.get(CONF_SOURCE_POINTS) or {})
        points = {}
        for key in PLACED:
            value = sources[key]
            point = self._points.get(key, {}).get(value or "")
            if value and value == saved.get(key):
                point = point or known.get(key)
            if point:
                points[key] = list(point)
        return points

    @property
    def _distance_unit(self) -> UnitOfLength:
        """Return miles with US units and kilometers otherwise. Data is in km."""
        if self.hass.config.units.length_unit == UnitOfLength.MILES:
            return UnitOfLength.MILES
        return UnitOfLength.KILOMETERS

    def _label(self, key: str, choice: Choice) -> str:
        """Label a source with its name, code and distance, where it has them."""
        label = choice.name
        if choice.code:
            label += f" ({choice.code.partition('_')[0]})"
        if choice.distance_km is None or (
            key == CONF_MARINE_ZONE and choice.distance_km == 0
        ):
            return label
        if self.hass.config.units.length_unit == UnitOfLength.MILES:
            return f"{label}, {choice.distance_km / 1.609344:.1f} mi"
        return f"{label}, {choice.distance_km:.1f} km"

    def _schema(self) -> probatio.Schema:
        return probatio.Schema(
            {
                probatio.Required(CONF_NAME): TextSelector(),
                probatio.Required(CONF_LOCATION): LocationSelector(
                    LocationSelectorConfig(radius=True, icon="mdi:sail-boat")
                ),
                probatio.Required(CONF_WATER_TYPE): _select(
                    profiles.WaterType, CONF_WATER_TYPE
                ),
                probatio.Optional(CONF_OFFSHORE): _select(
                    DIRECTIONS, "direction", multiple=True
                ),
                probatio.Optional(CONF_EXPOSED): _select(
                    DIRECTIONS, "direction", multiple=True
                ),
                probatio.Optional(CONF_FETCH): NumberSelector(
                    NumberSelectorConfig(
                        min=0,
                        step=0.1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement=self._distance_unit,
                    )
                ),
                probatio.Optional(CONF_DEPTH): NumberSelector(
                    NumberSelectorConfig(
                        step=0.1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement=self._depth_unit,
                    )
                ),
                probatio.Optional(CONF_NOTES): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
            }
        )

    @property
    def _depth_unit(self) -> UnitOfLength:
        """Return feet with US units and meters otherwise. Data is in meters."""
        if self.hass.config.units.length_unit == UnitOfLength.MILES:
            return UnitOfLength.FEET
        return UnitOfLength.METERS

    def _defaults(self) -> dict[str, Any]:
        return {
            CONF_LOCATION: {
                CONF_LATITUDE: self.hass.config.latitude,
                CONF_LONGITUDE: self.hass.config.longitude,
                CONF_RADIUS: profiles.DEFAULT_RADIUS,
            }
        }

    def _to_data(self, user_input: Mapping[str, Any]) -> dict[str, Any]:
        location = user_input[CONF_LOCATION]
        return {
            CONF_LATITUDE: location[CONF_LATITUDE],
            CONF_LONGITUDE: location[CONF_LONGITUDE],
            CONF_RADIUS: location.get(CONF_RADIUS, profiles.DEFAULT_RADIUS),
            CONF_WATER_TYPE: user_input[CONF_WATER_TYPE],
            CONF_OFFSHORE: profiles.in_order(
                user_input.get(CONF_OFFSHORE, ()), DIRECTIONS
            ),
            CONF_EXPOSED: profiles.in_order(
                user_input.get(CONF_EXPOSED, ()), DIRECTIONS
            ),
            CONF_FETCH: (
                round(
                    DistanceConverter.convert(
                        fetch, self._distance_unit, UnitOfLength.KILOMETERS
                    ),
                    3,
                )
                if (fetch := user_input.get(CONF_FETCH))
                else None
            ),
            CONF_NOTES: (user_input.get(CONF_NOTES) or "").strip(),
            # Zero is a depth: the bottom dries at chart datum.
            CONF_DEPTH: (
                round(
                    DistanceConverter.convert(
                        depth, self._depth_unit, UnitOfLength.METERS
                    ),
                    3,
                )
                if (depth := user_input.get(CONF_DEPTH)) is not None
                else None
            ),
        }

    def _to_form(self, subentry: ConfigSubentry) -> dict[str, Any]:
        data = subentry.data
        form: dict[str, Any] = {
            CONF_NAME: subentry.title,
            CONF_LOCATION: {
                key: data[key] for key in (CONF_LATITUDE, CONF_LONGITUDE, CONF_RADIUS)
            },
            CONF_WATER_TYPE: data[CONF_WATER_TYPE],
            CONF_OFFSHORE: list(data[CONF_OFFSHORE]),
            CONF_EXPOSED: list(data[CONF_EXPOSED]),
        }
        # As many decimals as it's kept with, so a short fetch in miles
        # isn't shown as 0 and dropped.
        if (fetch := data.get(CONF_FETCH)) is not None:
            form[CONF_FETCH] = round(
                DistanceConverter.convert(
                    fetch, UnitOfLength.KILOMETERS, self._distance_unit
                ),
                3,
            )
        if notes := data.get(CONF_NOTES):
            form[CONF_NOTES] = notes
        if (depth := data.get(CONF_DEPTH)) is not None:
            form[CONF_DEPTH] = round(
                DistanceConverter.convert(depth, UnitOfLength.METERS, self._depth_unit),
                1,
            )
        return form

    def _check(self, data: Mapping[str, Any]) -> dict[str, str]:
        errors = profiles.check_spot(data)
        # The radius is drawn on the location field's map.
        if CONF_RADIUS in errors:
            errors[CONF_LOCATION] = errors.pop(CONF_RADIUS)
        return errors


class BoatFlow(ProfileFlow):
    """Add or edit a boat."""

    @property
    def _length_unit(self) -> UnitOfLength:
        """Return feet with US units and meters otherwise. Data is in meters."""
        if self.hass.config.units.length_unit == UnitOfLength.MILES:
            return UnitOfLength.FEET
        return UnitOfLength.METERS

    def _schema(self) -> probatio.Schema:
        return probatio.Schema(
            {
                probatio.Required(CONF_NAME): TextSelector(),
                probatio.Required(CONF_SIZE_CLASS): _select(
                    profiles.SizeClass, CONF_SIZE_CLASS
                ),
                probatio.Required(CONF_LENGTH): NumberSelector(
                    NumberSelectorConfig(
                        min=0,
                        step=0.1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement=self._length_unit,
                    )
                ),
                probatio.Optional(CONF_DRAFT): NumberSelector(
                    NumberSelectorConfig(
                        min=0,
                        step=0.1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement=self._length_unit,
                    )
                ),
                probatio.Optional(CONF_LIGHTS, default=False): BooleanSelector(),
            }
        )

    def _to_data(self, user_input: Mapping[str, Any]) -> dict[str, Any]:
        length = DistanceConverter.convert(
            user_input[CONF_LENGTH], self._length_unit, UnitOfLength.METERS
        )
        return {
            CONF_SIZE_CLASS: user_input[CONF_SIZE_CLASS],
            CONF_LENGTH: round(length, 3),
            CONF_LIGHTS: user_input.get(CONF_LIGHTS, False),
            CONF_DRAFT: (
                round(
                    DistanceConverter.convert(
                        draft, self._length_unit, UnitOfLength.METERS
                    ),
                    3,
                )
                if (draft := user_input.get(CONF_DRAFT))
                else None
            ),
        }

    def _to_form(self, subentry: ConfigSubentry) -> dict[str, Any]:
        length = DistanceConverter.convert(
            subentry.data[CONF_LENGTH], UnitOfLength.METERS, self._length_unit
        )
        form = {
            CONF_NAME: subentry.title,
            CONF_SIZE_CLASS: subentry.data[CONF_SIZE_CLASS],
            CONF_LENGTH: round(length, 1),
            CONF_LIGHTS: subentry.data.get(CONF_LIGHTS, False),
        }
        if (draft := subentry.data.get(CONF_DRAFT)) is not None:
            form[CONF_DRAFT] = round(
                DistanceConverter.convert(
                    draft, UnitOfLength.METERS, self._length_unit
                ),
                1,
            )
        return form

    def _check(self, data: Mapping[str, Any]) -> dict[str, str]:
        return profiles.check_boat(data)


class SailorFlow(ProfileFlow):
    """Add or edit a sailor. Every sailor needs at least one boat.

    Comfort settings and automatic calendar adding are in sections that start
    folded away.
    """

    _users: list[SelectOptionDict]
    _weekdays: dict[str, str]

    async def _async_prepare(self) -> None:
        """Look up the people who can be linked to a sailor, and the day names.

        Days are named in Home Assistant's language, for errors in their hours.
        """
        users = await self.hass.auth.async_get_users()
        self._users = [
            SelectOptionDict(value=user.id, label=user.name or user.id)
            for user in sorted(users, key=lambda user: (user.name or "").casefold())
            if not user.system_generated and user.is_active
        ]
        found = await async_get_translations(
            self.hass, self.hass.config.language, "selector", {DOMAIN}
        )
        prefix = f"component.{DOMAIN}.selector.{CONF_DAYS}.options."
        self._weekdays = {day: found.get(prefix + day, day) for day in WEEKDAYS}

    def _boat_options(self) -> list[SelectOptionDict]:
        boats = sorted(
            self._subentries(SUBENTRY_BOAT), key=lambda boat: boat.title.casefold()
        )
        return [
            SelectOptionDict(value=boat.subentry_id, label=boat.title) for boat in boats
        ]

    def _spot_options(self) -> list[SelectOptionDict]:
        spots = sorted(
            self._subentries(SUBENTRY_SPOT), key=lambda spot: spot.title.casefold()
        )
        return [
            SelectOptionDict(value=spot.subentry_id, label=spot.title) for spot in spots
        ]

    @property
    def _temperature_unit(self) -> str:
        return self.hass.config.units.temperature_unit

    def _abort_reason(self) -> str | None:
        return None if self._subentries(SUBENTRY_BOAT) else "no_boats"

    def _schema(self) -> probatio.Schema:
        boats = self._boat_options()
        wind = NumberSelectorConfig(
            min=0,
            max=profiles.MAX_IDEAL_WIND,
            step=1,
            mode=NumberSelectorMode.BOX,
            unit_of_measurement=UnitOfSpeed.KNOTS,
        )
        return probatio.Schema(
            {
                probatio.Required(CONF_NAME): TextSelector(),
                probatio.Required(CONF_SKILL): _select(profiles.Skill, CONF_SKILL),
                probatio.Required(CONF_DEFAULT_BOAT): SelectSelector(
                    SelectSelectorConfig(
                        options=boats, mode=SelectSelectorMode.DROPDOWN
                    )
                ),
                probatio.Optional(CONF_OTHER_BOATS): SelectSelector(
                    SelectSelectorConfig(
                        options=boats, multiple=True, mode=SelectSelectorMode.DROPDOWN
                    )
                ),
                probatio.Required(CONF_DAYS): _select(
                    WEEKDAYS, CONF_DAYS, multiple=True, mode=SelectSelectorMode.LIST
                ),
                # Each day's stretches of hours, such as 9 to 11 and 3 to 7.
                probatio.Required(CONF_HOURS): section(
                    probatio.Schema(
                        {probatio.Optional(day): _hours_selector() for day in WEEKDAYS}
                    ),
                    {"collapsed": False},
                ),
                probatio.Optional(CONF_USER): SelectSelector(
                    SelectSelectorConfig(
                        options=self._users, mode=SelectSelectorMode.DROPDOWN
                    )
                ),
                probatio.Required(CONF_COMFORT): section(
                    probatio.Schema(
                        {
                            probatio.Optional(CONF_IDEAL_LOW): NumberSelector(wind),
                            probatio.Optional(CONF_IDEAL_HIGH): NumberSelector(wind),
                            probatio.Optional(CONF_COLDEST): NumberSelector(
                                NumberSelectorConfig(
                                    step=1,
                                    mode=NumberSelectorMode.BOX,
                                    unit_of_measurement=self._temperature_unit,
                                )
                            ),
                            probatio.Required(CONF_RAIN): _select(
                                profiles.RainTolerance, CONF_RAIN
                            ),
                        }
                    ),
                    {"collapsed": True},
                ),
                probatio.Required(CONF_AUTO_CALENDAR): section(
                    probatio.Schema(
                        {
                            probatio.Optional(CONF_CALENDAR): EntitySelector(
                                EntitySelectorConfig(
                                    filter=EntityWithDeviceFilterSelectorConfig(
                                        domain="calendar",
                                        supported_features=[
                                            "calendar.CalendarEntityFeature.CREATE_EVENT"
                                        ],
                                    )
                                )
                            ),
                            probatio.Optional(CONF_AUTO_DAYS): _select(
                                WEEKDAYS, CONF_DAYS, multiple=True
                            ),
                            probatio.Optional(CONF_MIN_SCORE): _select(
                                map(str, profiles.MIN_SCORES), CONF_MIN_SCORE
                            ),
                            probatio.Optional(CONF_AHEAD): _select(
                                map(str, profiles.AHEAD_DAYS),
                                CONF_AHEAD,
                                mode=SelectSelectorMode.DROPDOWN,
                            ),
                            probatio.Optional(CONF_AUTO_SPOTS): SelectSelector(
                                SelectSelectorConfig(
                                    options=self._spot_options(),
                                    multiple=True,
                                    mode=SelectSelectorMode.DROPDOWN,
                                )
                            ),
                        }
                    ),
                    {"collapsed": True},
                ),
            }
        )

    def _defaults(self) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            CONF_DAYS: list(WEEKDAYS),
            CONF_HOURS: {},
            CONF_COMFORT: {CONF_RAIN: profiles.RainTolerance.SOME.value},
            CONF_AUTO_CALENDAR: _auto_defaults(self._spot_options()),
        }
        if len(boats := self._boat_options()) == 1:
            defaults[CONF_DEFAULT_BOAT] = boats[0]["value"]
        return defaults

    def _to_data(self, user_input: Mapping[str, Any]) -> dict[str, Any]:
        default = user_input[CONF_DEFAULT_BOAT]
        comfort = user_input.get(CONF_COMFORT, {})
        coldest = comfort.get(CONF_COLDEST)
        if coldest is not None:
            coldest = round(
                TemperatureConverter.convert(
                    coldest, self._temperature_unit, UnitOfTemperature.CELSIUS
                ),
                1,
            )
        auto = user_input.get(CONF_AUTO_CALENDAR, {})
        days = profiles.in_order(user_input[CONF_DAYS], WEEKDAYS)
        # Only the days they sail keep their hours.
        times = user_input.get(CONF_HOURS, {})
        return {
            CONF_SKILL: user_input[CONF_SKILL],
            CONF_BOATS: list(
                dict.fromkeys([default, *user_input.get(CONF_OTHER_BOATS, ())])
            ),
            CONF_DAYS: days,
            CONF_HOURS: {day: _day_data(times.get(day) or ()) for day in days},
            CONF_USER: user_input.get(CONF_USER) or None,
            CONF_COMFORT: {
                CONF_IDEAL_LOW: comfort.get(CONF_IDEAL_LOW),
                CONF_IDEAL_HIGH: comfort.get(CONF_IDEAL_HIGH),
                CONF_COLDEST: coldest,
                CONF_RAIN: comfort.get(CONF_RAIN, profiles.RainTolerance.SOME.value),
            },
            CONF_AUTO_CALENDAR: {
                CONF_CALENDAR: auto[CONF_CALENDAR],
                CONF_DAYS: profiles.in_order(auto.get(CONF_AUTO_DAYS, ()), WEEKDAYS),
                CONF_MIN_SCORE: int(auto.get(CONF_MIN_SCORE, profiles.MIN_SCORES[0])),
                CONF_AHEAD: int(auto.get(CONF_AHEAD, profiles.AHEAD_DAYS[1])),
                CONF_SPOTS: list(auto.get(CONF_AUTO_SPOTS, ())),
            }
            if auto.get(CONF_CALENDAR)
            else None,
        }

    def _to_form(self, subentry: ConfigSubentry) -> dict[str, Any]:
        data = subentry.data
        # Boats and spots removed since aren't choices any more.
        existing = {option["value"] for option in self._boat_options()}
        boats = [boat for boat in data[CONF_BOATS] if boat in existing]
        spots = {option["value"] for option in self._spot_options()}
        comfort = dict(data.get(CONF_COMFORT) or {})
        # Shown exactly, so saving again doesn't change it: it's kept to a
        # tenth of a degree Celsius, which is two decimals in Fahrenheit.
        if comfort.get(CONF_COLDEST) is not None:
            comfort[CONF_COLDEST] = round(
                TemperatureConverter.convert(
                    comfort[CONF_COLDEST],
                    UnitOfTemperature.CELSIUS,
                    self._temperature_unit,
                ),
                2,
            )
        auto = data.get(CONF_AUTO_CALENDAR)
        form: dict[str, Any] = {
            CONF_NAME: subentry.title,
            CONF_SKILL: data[CONF_SKILL],
            CONF_DAYS: list(data[CONF_DAYS]),
            # A day free from sunrise to sunset has no stretches to show.
            CONF_HOURS: {
                day: [
                    {
                        key: value
                        for key, value in (
                            (CONF_START, item.start),
                            (CONF_END, item.end),
                        )
                        if value
                    }
                    for item in hours
                ]
                for day, hours in profiles.week_hours(data).items()
                if hours != profiles.ALL_DAY
            },
            CONF_COMFORT: {
                CONF_RAIN: profiles.RainTolerance.SOME.value,
                **{key: value for key, value in comfort.items() if value is not None},
            },
            CONF_AUTO_CALENDAR: {
                CONF_CALENDAR: auto[CONF_CALENDAR],
                CONF_AUTO_DAYS: list(auto[CONF_DAYS]),
                CONF_MIN_SCORE: str(auto[CONF_MIN_SCORE]),
                CONF_AHEAD: str(auto[CONF_AHEAD]),
                CONF_AUTO_SPOTS: [spot for spot in auto[CONF_SPOTS] if spot in spots],
            }
            if auto
            else _auto_defaults(self._spot_options()),
        }
        if boats:
            form[CONF_DEFAULT_BOAT] = boats[0]
            form[CONF_OTHER_BOATS] = boats[1:]
        if data.get(CONF_USER):
            form[CONF_USER] = data[CONF_USER]
        return form

    def _check(self, data: Mapping[str, Any]) -> dict[str, str]:
        boats = {option["value"] for option in self._boat_options()}
        spots = {option["value"] for option in self._spot_options()}
        errors = profiles.check_sailor(data, boats, spots)
        # Boat problems show on the usual boat, the one field that's required.
        if CONF_BOATS in errors:
            errors[CONF_DEFAULT_BOAT] = errors.pop(CONF_BOATS)
        # A day's hours show their problem above the hours, naming the day:
        # Home Assistant shows no errors on the fields inside a section.
        by_day = {day: errors.pop(day) for day in WEEKDAYS if day in errors}
        if by_day:
            day, error = next(iter(by_day.items()))
            errors[CONF_HOURS] = error
            self._placeholders["day"] = self._weekdays[day]
        if (auto := data[CONF_AUTO_CALENDAR]) and not (
            (entity := calendar_entity(self.hass, auto[CONF_CALENDAR]))
            and supports(entity, CalendarEntityFeature.CREATE_EVENT)
        ):
            errors[CONF_CALENDAR] = "calendar_read_only"
        # So do comfort and automatic adding: the first problem in each.
        for name, fields in SECTION_FIELDS.items():
            if found := [errors.pop(field) for field in fields if field in errors]:
                errors[name] = found[0]
        return errors


def _hours_selector() -> ObjectSelector:
    """Return a list of one day's stretches of hours, each a start and an end.

    A stretch's empty start or end is sunrise or sunset, and a day without
    any is free from sunrise to sunset.
    """
    return ObjectSelector(
        ObjectSelectorConfig(
            fields={
                CONF_START: {"selector": TimeSelector(), "required": False},
                CONF_END: {"selector": TimeSelector(), "required": False},
            },
            multiple=True,
            translation_key=CONF_HOURS,
        )
    )


def _day_data(items: Iterable[Mapping[str, Any]]) -> list[dict[str, str | None]]:
    """Return a day's stretches from the form as they're saved, earliest first.

    Home Assistant lets through list items that aren't stretches, such as an
    empty string; they're left out.
    """
    return profiles.hours_data(
        profiles.day_hours(
            [
                {key: profiles.clock(item.get(key)) for key in (CONF_START, CONF_END)}
                for item in items
                if isinstance(item, Mapping)
            ]
        )
    )


def _auto_defaults(spots: list[SelectOptionDict]) -> dict[str, Any]:
    """Return automatic adding's suggestions: weekends, good, three days."""
    return {
        CONF_AUTO_DAYS: ["sat", "sun"],
        CONF_MIN_SCORE: str(profiles.MIN_SCORES[0]),
        CONF_AHEAD: str(profiles.AHEAD_DAYS[1]),
        CONF_AUTO_SPOTS: [spot["value"] for spot in spots],
    }


def _select(
    options: Iterable[str],
    translation_key: str,
    *,
    multiple: bool = False,
    mode: SelectSelectorMode | None = None,
) -> SelectSelector:
    """Return a selector for fixed options, labeled by the translations."""
    if mode is None:
        mode = SelectSelectorMode.DROPDOWN if multiple else SelectSelectorMode.LIST
    return SelectSelector(
        SelectSelectorConfig(
            options=[str(option) for option in options],
            translation_key=translation_key,
            multiple=multiple,
            mode=mode,
        )
    )
