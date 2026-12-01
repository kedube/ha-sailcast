"""What SailCast keeps between restarts for the panel and planned sails.

Preferences are kept for each Home Assistant user, so the panel opens on
their spot, sailor, boat, view and theme on every device. Planned sails are
the calendar events SailCast added, one at a time from the panel or
automatically, so it can watch their forecast and take them out again. Days
someone took an automatic event out of are kept too, so it isn't added again.
So are the hours a sailor set for single dates, such as a day off, until the
date has passed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime
import logging
from typing import Any, Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .profiles import DayHours, day_hours, hours_data

STORAGE_VERSION: Final = 1
STORAGE_KEY: Final = f"{DOMAIN}.panel"
SAVE_DELAY: Final = 2.0

# The preferences the panel keeps for each user.
PREFERENCES: Final = ("spot", "sailor", "boat", "view", "theme", "calendar")

DATA_STORE: HassKey[SailCastStore] = HassKey(f"{DOMAIN}_store")

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True, kw_only=True)
class PlannedSail:
    """A calendar event SailCast added, and what it last knew of its forecast.

    `uid` and `recurrence_id` identify the event in its calendar, when the
    calendar says. `score` is the forecast's score when it was added, and
    `worse` whether its forecast has got worse since. `user` is who added it;
    automatic events have none.
    """

    id: str
    sailor: str
    boat: str
    spot: str
    calendar: str
    start: datetime
    end: datetime
    title: str
    auto: bool = False
    watch: bool = True
    user: str | None = None
    uid: str | None = None
    recurrence_id: str | None = None
    score: int | None = None
    worse: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Return the sail as JSON-ready data."""
        data = asdict(self)
        data["start"] = self.start.isoformat()
        data["end"] = self.end.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PlannedSail:
        """Read a saved sail, ignoring keys from other versions.

        Raises KeyError, TypeError or ValueError if it can't be read.
        """
        known = {field.name for field in fields(cls)}
        values = {key: value for key, value in data.items() if key in known}
        values["start"] = datetime.fromisoformat(data["start"])
        values["end"] = datetime.fromisoformat(data["end"])
        if values["start"].tzinfo is None or values["end"].tzinfo is None:
            raise ValueError("A planned sail's times have no time zone")
        return cls(**values)


class SailCastStore:
    """Preferences, planned sails, skipped days and the hours set for dates.

    Each is saved shortly after a change. Planners take turns with `lock` to
    add, move and take out planned sails, so an entry that's reloading and
    the one replacing it never change them at once.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Set up the store; call async_load before using it."""
        self.lock = asyncio.Lock()
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._preferences: dict[str, dict[str, str]] = {}
        self._planned: dict[str, PlannedSail] = {}
        self._skipped: dict[str, set[date]] = {}
        self._hours: dict[str, dict[date, DayHours | None]] = {}

    async def async_load(self) -> None:
        """Read what was saved.

        Anything that can't be read, such as a file edited by hand, is left
        out and logged, so the rest still loads.
        """
        # A file edited by hand may hold anything.
        stored: Any = await self._store.async_load() or {}
        if not isinstance(stored, dict):
            _LOGGER.warning("Ignoring SailCast's saved panel data, which is unreadable")
            stored = {}
        self._preferences = dict(
            _each(
                stored.get("preferences"),
                "preferences",
                dict,
                lambda user, values: (str(user), dict(values)),
            )
        )
        self._planned = {
            sail.id: sail
            for sail in _each(
                stored.get("planned"),
                "planned sails",
                list,
                lambda _, data: PlannedSail.from_dict(data),
            )
        }
        self._skipped = dict(
            _each(
                stored.get("skipped"),
                "skipped days",
                dict,
                lambda sailor, days: (
                    str(sailor),
                    set(
                        _each(
                            days,
                            "skipped days",
                            list,
                            lambda _, day: date.fromisoformat(day),
                        )
                    ),
                ),
            )
        )
        # Dates saved before a day could have several stretches hold one.
        self._hours = dict(
            _each(
                stored.get("hours"),
                "hours for dates",
                dict,
                lambda sailor, days: (
                    str(sailor),
                    dict(_each(days, "hours for dates", dict, _day_hours)),
                ),
            )
        )

    def preferences(self, user: str) -> dict[str, str]:
        """Return a user's preferences."""
        return dict(self._preferences.get(user, {}))

    @callback
    def set_preferences(
        self, user: str, changes: Mapping[str, str | None]
    ) -> dict[str, str]:
        """Change some of a user's preferences; None removes one."""
        current = self._preferences.setdefault(user, {})
        for key, value in changes.items():
            if key not in PREFERENCES:
                continue
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        self.async_changed()
        return dict(current)

    @property
    def planned(self) -> list[PlannedSail]:
        """Return every planned sail, earliest first."""
        return sorted(self._planned.values(), key=lambda sail: sail.start)

    def get(self, sail_id: str) -> PlannedSail | None:
        """Return a planned sail."""
        return self._planned.get(sail_id)

    @callback
    def add(self, sail: PlannedSail) -> None:
        """Keep a new planned sail."""
        self._planned[sail.id] = sail
        self.async_changed()

    @callback
    def remove(self, sail_id: str) -> PlannedSail | None:
        """Forget a planned sail."""
        sail = self._planned.pop(sail_id, None)
        self.async_changed()
        return sail

    def skipped(self, sailor: str) -> set[date]:
        """Return the days a sailor took an automatic event out of."""
        return set(self._skipped.get(sailor, ()))

    @callback
    def skip(self, sailor: str, day: date) -> None:
        """Remember not to add an automatic event on a day again."""
        self._skipped.setdefault(sailor, set()).add(day)
        self.async_changed()

    @callback
    def set_skipped(self, sailor: str, days: Iterable[date]) -> None:
        """Replace the days a sailor took out, so some can be added again."""
        self._skipped[sailor] = set(days)
        self.async_changed()

    def hours(self, sailor: str) -> dict[date, DayHours | None]:
        """Return the hours a sailor set for single dates; None is not sailing."""
        return dict(self._hours.get(sailor, {}))

    @callback
    def set_hours(self, sailor: str, day: date, hours: DayHours | None) -> None:
        """Set a sailor's hours for one date: None for not sailing."""
        self._hours.setdefault(sailor, {})[day] = hours
        self.async_changed()

    @callback
    def clear_hours(self, sailor: str, day: date) -> None:
        """Go back to a sailor's usual hours on a date."""
        self._hours.get(sailor, {}).pop(day, None)
        self.async_changed()

    @callback
    def forget_before(self, day: date) -> None:
        """Drop skipped days and the hours set for dates that have passed."""
        for sailor, days in self._skipped.items():
            self._skipped[sailor] = {kept for kept in days if kept >= day}
        for sailor, hours in self._hours.items():
            self._hours[sailor] = {
                kept: value for kept, value in hours.items() if kept >= day
            }

    @callback
    def forget_sailor(self, sailor: str) -> list[PlannedSail]:
        """Drop a removed sailor's sails, skipped days and hours; return the sails."""
        gone = [sail for sail in self._planned.values() if sail.sailor == sailor]
        for sail in gone:
            del self._planned[sail.id]
        self._skipped.pop(sailor, None)
        self._hours.pop(sailor, None)
        self.async_changed()
        return gone

    @callback
    def async_changed(self) -> None:
        """Save soon."""
        self._store.async_delay_save(self._data, SAVE_DELAY)

    async def async_remove(self) -> None:
        """Forget everything and delete the file, when SailCast is deleted."""
        self._preferences, self._planned, self._skipped = {}, {}, {}
        self._hours = {}
        await self._store.async_remove()

    def _data(self) -> dict[str, Any]:
        return {
            "preferences": self._preferences,
            "planned": [sail.as_dict() for sail in self.planned],
            "skipped": {
                sailor: sorted(day.isoformat() for day in days)
                for sailor, days in self._skipped.items()
                if days
            },
            "hours": {
                sailor: {
                    day.isoformat(): None if value is None else hours_data(value)
                    for day, value in sorted(hours.items())
                }
                for sailor, hours in self._hours.items()
                if hours
            },
        }


def _day_hours(day: str, times: Any) -> tuple[date, DayHours | None]:
    """Read a date's saved hours: None for not sailing."""
    return date.fromisoformat(day), None if times is None else day_hours(times)


def _each[T](
    items: Any,
    section: str,
    kind: type[list[Any]] | type[dict[Any, Any]],
    read: Callable[[Any, Any], T],
) -> list[T]:
    """Return what can be read of a saved list or dict, logging what can't.

    `read` is given each index and item of a list, or key and value of a
    dict. Nothing saved reads as empty.
    """
    if items is None:
        return []
    if not isinstance(items, kind):
        _LOGGER.warning("Ignoring SailCast's saved %s, which can't be read", section)
        return []
    found = []
    for key, value in enumerate(items) if isinstance(items, list) else items.items():
        try:
            found.append(read(key, value))
        except AttributeError, KeyError, TypeError, ValueError:
            _LOGGER.warning(
                "Ignoring one of SailCast's saved %s, which can't be read", section
            )
    return found
