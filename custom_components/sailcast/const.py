"""Constants for SailCast."""

from typing import Final

DOMAIN: Final = "sailcast"
NAME: Final = "SailCast"

SUBENTRY_SPOT: Final = "spot"
SUBENTRY_BOAT: Final = "boat"
SUBENTRY_SAILOR: Final = "sailor"

CONF_AHEAD: Final = "ahead"
# The AI briefing option (named for the day summary it replaced), and the AI task
# it uses, or Home Assistant's default.
CONF_AI_SUMMARY: Final = "ai_summary"
CONF_AI_TASK: Final = "ai_task"
CONF_AIRPORT: Final = "airport"
CONF_AUTO_CALENDAR: Final = "auto_calendar"
# Automatic adding's days and spots, where the form also has a sailor's days.
CONF_AUTO_DAYS: Final = "auto_days"
CONF_AUTO_SPOTS: Final = "auto_spots"
CONF_BOATS: Final = "boats"
CONF_BUOY: Final = "buoy"
CONF_CALENDAR: Final = "calendar"
CONF_COLDEST: Final = "coldest"
CONF_COMFORT: Final = "comfort"
CONF_CURRENT_STATION: Final = "current_station"
CONF_DAYS: Final = "days"
CONF_DEFAULT_BOAT: Final = "default_boat"
CONF_DEPTH: Final = "depth"
CONF_DRAFT: Final = "draft"
CONF_END: Final = "end"
CONF_EXPOSED: Final = "exposed"
CONF_FETCH: Final = "fetch"
CONF_NOTES: Final = "notes"
CONF_HOURS: Final = "hours"
CONF_IDEAL_HIGH: Final = "ideal_high"
CONF_IDEAL_LOW: Final = "ideal_low"
CONF_LENGTH: Final = "length"
CONF_LIGHTS: Final = "lights"
CONF_MARINE_ZONE: Final = "marine_zone"
CONF_MIN_SCORE: Final = "min_score"
CONF_OFFSHORE: Final = "offshore"
CONF_OTHER_BOATS: Final = "other_boats"
CONF_RAIN: Final = "rain"
CONF_SENSORS: Final = "sensors"
CONF_SIZE_CLASS: Final = "size_class"
CONF_SKILL: Final = "skill"
CONF_SOURCE_NAMES: Final = "source_names"
CONF_SOURCE_POINTS: Final = "source_points"
CONF_SPOTS: Final = "spots"
CONF_START: Final = "start"
CONF_TIDE_STATION: Final = "tide_station"
CONF_USER: Final = "user"
CONF_WATER_TYPE: Final = "water_type"
CONF_WORLDTIDES_KEY: Final = "worldtides_key"

# Sent whenever the results, planned sails or profiles change, so open panels
# can ask for the forecast again.
SIGNAL_UPDATED: Final = f"{DOMAIN}_updated"

# A spot's current station when its currents come from the ocean model at
# the pin, which is rough and only ever picked by hand.
CURRENT_MODEL: Final = "model"
