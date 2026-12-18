"""Planned sails: sailing windows in your own calendar.

Windows go into a calendar that accepts new events, such as Local Calendar,
Google Calendar or CalDAV, one at a time from the panel or automatically.
Automatic adding puts each chosen day's best window in, at most one a day for
each sailor, and keeps it in step with the forecast: it moves the event when
the window shifts by 30 minutes or more or the sailor's usual boat changes,
and takes it out when the window goes away or the day is no longer chosen.
A day without a forecast yet, such as while the forecast can't be fetched,
is left as it is. From 6 PM the evening before, it leaves the event alone
and warns instead. A day someone takes an automatic event out of isn't added
again.

Every planned sail is watched. When its forecast gets worse (any hour below
good, or the score under 60), SailCast posts a notification and fires a
sailcast_planned_sail_changed event.

Events and notifications are written in Home Assistant's language, except an
event someone adds from the panel, which is in theirs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, tzinfo
import logging
import statistics
from typing import TYPE_CHECKING, Any, Final

from homeassistant.components import persistent_notification
from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.components.calendar.const import (
    DATA_COMPONENT,
    EVENT_DESCRIPTION,
    EVENT_END,
    EVENT_LOCATION,
    EVENT_START,
    EVENT_SUMMARY,
)
from homeassistant.const import WEEKDAYS
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
from homeassistant.util.ulid import ulid_now

from .const import DOMAIN, SIGNAL_UPDATED
from .limits import Level
from .outlook import BoatOutlook, Results
from .profiles import AutoCalendar, Profiles, Sailor
from .rating import Reason
from .scoring import WINDOW_SCORE, Window, round_half_up
from .storage import PlannedSail, SailCastStore
from .summary import hours_between, summarize, summarize_current
from .timeline import HOUR
from .wording import Wording

if TYPE_CHECKING:
    from .coordinator import ResultsCoordinator

_LOGGER = logging.getLogger(__name__)

# Automatic events stay put from this time the evening before.
FREEZE_AT: Final = time(18)
# An automatic event moves when its window shifts by this much or more.
MOVE_AFTER: Final = timedelta(minutes=30)
# Planned sails are kept this long after they end.
KEEP_PAST: Final = timedelta(days=1)
# How far around a sail to look for its event in the calendar.
LOOK_AROUND: Final = timedelta(hours=12)

EVENT_PLANNED_SAIL_CHANGED: Final = "sailcast_planned_sail_changed"


@dataclass(frozen=True, slots=True)
class SailStatus:
    """How a planned sail's forecast looks now, for its hours still to come.

    `level` is the worst rating and `score` the average. Both are None when
    there's no forecast for those hours.
    """

    level: Level | None
    score: int | None
    reasons: tuple[Reason, ...] = ()

    @property
    def worse(self) -> bool:
        """Return whether the sail no longer looks good."""
        if self.level is None:
            return False
        return self.level > Level.GOOD or (
            self.score is not None and self.score < WINDOW_SCORE
        )

    def as_dict(self) -> dict[str, Any]:
        """Return the status for the panel."""
        return {
            "rating": None if self.level is None else self.level.key,
            "score": self.score,
            "worse": self.worse,
            "reasons": [reason.as_dict() for reason in self.reasons],
        }


def sail_status(sail: PlannedSail, results: Results, now: datetime) -> SailStatus:
    """Return a planned sail's status from the latest results."""
    outlook = results.outlook(sail.sailor, sail.spot)
    boat = (
        next((item for item in outlook.boats if item.boat.id == sail.boat), None)
        if outlook
        else None
    )
    if boat is None:
        return SailStatus(None, None)
    items = [
        item
        for item in boat.hours
        if item.score is not None
        and item.hour.start < sail.end
        and item.hour.start + HOUR > max(sail.start, now)
    ]
    if not items:
        return SailStatus(None, None)
    worst = max(items, key=lambda item: item.rating.level)
    score = round_half_up(statistics.fmean(item.score or 0 for item in items))
    return SailStatus(worst.rating.level, score, worst.rating.reasons)


def calendar_entity(hass: HomeAssistant, entity_id: str) -> CalendarEntity | None:
    """Return a calendar entity, if it's loaded."""
    if (component := hass.data.get(DATA_COMPONENT)) is None:
        return None
    return component.get_entity(entity_id)


def supports(entity: CalendarEntity, feature: CalendarEntityFeature) -> bool:
    """Return whether a calendar can do something to its events."""
    return bool((entity.supported_features or 0) & feature)


class Planner:
    """Adds, watches and takes out the planned sails of one SailCast entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        store: SailCastStore,
        profiles: Profiles,
        results: ResultsCoordinator,
    ) -> None:
        """Set up the planner."""
        self.hass = hass
        self.store = store
        self.profiles = profiles
        self.results = results

    def status(self, sail: PlannedSail) -> SailStatus:
        """Return a planned sail's status now."""
        return sail_status(sail, self.results.data, dt_util.utcnow())

    def writable(self, entity_id: str) -> CalendarEntity:
        """Return a calendar that accepts new events, or raise."""
        entity = calendar_entity(self.hass, entity_id)
        if entity is None or not supports(entity, CalendarEntityFeature.CREATE_EVENT):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="calendar_read_only",
                translation_placeholders={"calendar": entity_id},
            )
        return entity

    async def async_add(
        self,
        *,
        sailor: str,
        boat: str,
        spot: str,
        calendar: str,
        start: datetime,
        end: datetime,
        title: str,
        watch: bool,
        user: str | None,
        language: str | None = None,
    ) -> PlannedSail:
        """Add an event to a calendar and start watching its forecast.

        Its description is in `language`, or Home Assistant's.
        """
        entity = self.writable(calendar)
        wording = await Wording.async_load(self.hass, language)
        sail = PlannedSail(
            id=ulid_now(),
            sailor=sailor,
            boat=boat,
            spot=spot,
            calendar=calendar,
            start=dt_util.as_utc(start),
            end=dt_util.as_utc(end),
            title=title,
            watch=watch,
            user=user,
        )
        # Warnings are about changes from here on.
        status = self.status(sail)
        sail.score, sail.worse = status.score, status.worse
        async with self.store.lock:
            await self._async_create_event(entity, sail, wording)
        self._async_signal()
        return sail

    async def async_remove(self, sail: PlannedSail) -> bool:
        """Take an event out of its calendar and stop watching it.

        Returns whether the event was deleted. Calendars that can't delete
        events, such as CalDAV, keep it; SailCast only stops watching. An
        automatic event's day isn't added again.
        """
        async with self.store.lock:
            deleted = await self._async_delete_event(sail)
            if sail.auto:
                self.store.skip(sail.sailor, self._local_date(sail.start))
            self.store.remove(sail.id)
        self._async_dismiss(sail)
        self._async_signal()
        return deleted

    async def async_sync(self) -> None:
        """Keep automatic events in step and check every sail's forecast.

        A calendar that fails, whatever the error, is logged and passed over,
        so the other sailors' events and the watching go on.
        """
        wording = await Wording.async_load(self.hass)
        async with self.store.lock:
            now = dt_util.utcnow()
            changed = await self._async_forget_stale(now)
            for sailor in self.profiles.sailors.values():
                try:
                    changed |= await self._async_sync_auto(sailor, now, wording)
                except Exception as err:
                    # Some days may have changed before it failed.
                    changed = True
                    _LOGGER.warning(
                        "Couldn't update %s's automatic calendar: %s",
                        sailor.name,
                        err,
                        exc_info=not isinstance(err, HomeAssistantError),
                    )
            changed |= self._watch(now, wording)
        if changed:
            self._async_signal()

    async def _async_forget_stale(self, now: datetime) -> bool:
        """Drop sails long past, or whose sailor, boat or spot is gone.

        A sailor's automatic events still to come whose boat or spot is gone
        are taken out of the calendar too, as the day's best window goes in
        again. If one can't be, its day is skipped, so it isn't added twice.
        A removed sailor's events stay.
        """
        profiles = self.profiles
        gone = [
            sail
            for sail in self.store.planned
            if sail.end < now - KEEP_PAST
            or sail.sailor not in profiles.sailors
            or sail.boat not in profiles.boats
            or sail.spot not in profiles.spots
        ]
        for sail in gone:
            if (
                sail.auto
                and sail.start > now
                and sail.sailor in profiles.sailors
                and not await self._async_delete_event(sail)
            ):
                self.store.skip(sail.sailor, self._local_date(sail.start))
            self.store.remove(sail.id)
            self._async_dismiss(sail)
        self.store.forget_before(self._local_date(now))
        return bool(gone)

    async def _async_sync_auto(
        self, sailor: Sailor, now: datetime, wording: Wording
    ) -> bool:
        """Add, move or take out a sailor's automatic events.

        Events on days no longer chosen go first. A chosen day without a
        forecast for every spot is left as it is, since its best window
        can't be told.
        """
        auto = sailor.auto_calendar if sailor.boats else None
        zone = dt_util.get_default_time_zone()
        today = now.astimezone(zone).date()
        chosen = (
            {
                day
                for day in (
                    today + timedelta(days=offset) for offset in range(auto.ahead + 1)
                )
                if WEEKDAYS[day.weekday()] in auto.days
            }
            if auto
            else set()
        )
        changed = await self._async_take_out_unchosen(sailor, chosen, now, zone)
        if auto is None:
            return changed
        entity = calendar_entity(self.hass, auto.calendar)
        if entity is None or not supports(entity, CalendarEntityFeature.CREATE_EVENT):
            return changed
        for day in sorted(chosen - self.store.skipped(sailor.id)):
            if not self._covered(sailor, auto, day):
                continue
            best = self._best_window(sailor, auto, day, now)
            existing = next(
                (
                    sail
                    for sail in self.store.planned
                    if sail.auto
                    and sail.sailor == sailor.id
                    and self._local_date(sail.start) == day
                ),
                None,
            )
            if existing is None:
                if best is not None:
                    spot, window = best
                    sail = PlannedSail(
                        id=ulid_now(),
                        sailor=sailor.id,
                        boat=sailor.boats[0],
                        spot=spot,
                        calendar=auto.calendar,
                        start=window.start,
                        end=window.end,
                        title=self._title(spot, wording),
                        auto=True,
                        score=window.score,
                    )
                    await self._async_create_event(entity, sail, wording)
                    changed = True
                continue
            # It's looked for in its own calendar, which may not be the one
            # automatic events go into now.
            own = (
                entity
                if existing.calendar == auto.calendar
                else calendar_entity(self.hass, existing.calendar)
            )
            if own is not None and not await self._async_still_there(own, existing):
                # Taken out in the calendar app, so it stays out.
                self.store.skip(sailor.id, day)
                self.store.remove(existing.id)
                self._async_dismiss(existing)
                changed = True
                continue
            if (
                _frozen(day, now, zone)
                or existing.start <= now
                or existing.calendar != auto.calendar
            ):
                # Leave it alone; watching warns if its forecast gets worse.
                continue
            if best is None:
                # Kept until its event is really gone, so it isn't left in
                # the calendar unwatched and a second one added later.
                if await self._async_delete_event(existing):
                    self.store.remove(existing.id)
                    self._async_dismiss(existing)
                    changed = True
                continue
            spot, window = best
            boat = sailor.boats[0]
            if (
                spot != existing.spot
                or boat != existing.boat
                or abs(window.start - existing.start) >= MOVE_AFTER
                or abs(window.end - existing.end) >= MOVE_AFTER
            ):
                changed |= await self._async_move(
                    entity, existing, spot, window, wording, boat=boat
                )
        return changed

    async def _async_take_out_unchosen(
        self, sailor: Sailor, chosen: set[date], now: datetime, zone: tzinfo
    ) -> bool:
        """Take out a sailor's automatic events on days no longer chosen.

        That's a day left out, fewer days ahead, or automatic adding turned
        off. Events that have started, or whose day is frozen from 6 PM the
        evening before, stay and are still watched, and so are events their
        calendar can't delete.
        """
        changed = False
        for sail in self.store.planned:
            if not sail.auto or sail.sailor != sailor.id:
                continue
            day = self._local_date(sail.start)
            if day in chosen or sail.start <= now or _frozen(day, now, zone):
                continue
            if await self._async_delete_event(sail):
                self.store.remove(sail.id)
                self._async_dismiss(sail)
                changed = True
        return changed

    def _covered(self, sailor: Sailor, auto: AutoCalendar, day: date) -> bool:
        """Return whether every spot has a full forecast for a day, waves too.

        Without one, as when the forecast couldn't be fetched after a restart,
        no window doesn't mean the day's window went away. Hours whose waves
        aren't known are at best caution, so they make no window either: the
        wave forecast failing, or a lake's shoreline not measured yet, mustn't
        take events out.
        """
        results = self.results.data
        for spot in auto.spots:
            conditions = results.conditions.get(spot)
            if conditions is None or results.outlook(sailor.id, spot) is None:
                return False
            hours = [
                hour for hour in conditions.hours if self._local_date(hour.start) == day
            ]
            if not hours or any(hour.wave_height is None for hour in hours):
                return False
        return True

    def _best_window(
        self, sailor: Sailor, auto: AutoCalendar, day: date, now: datetime
    ) -> tuple[str, Window] | None:
        """Return the day's best window that's still to come, across the spots."""
        best: tuple[str, Window] | None = None
        for spot in auto.spots:
            outlook = self.results.data.outlook(sailor.id, spot)
            boat: BoatOutlook | None = outlook.default if outlook else None
            if boat is None:
                continue
            for day_outlook in boat.days:
                if day_outlook.daylight.date != day:
                    continue
                for window in day_outlook.windows:
                    if (
                        window.score >= auto.min_score
                        and window.start > now
                        and (best is None or window.average > best[1].average)
                    ):
                        best = (spot, window)
        return best

    async def _async_move(
        self,
        entity: CalendarEntity,
        sail: PlannedSail,
        spot: str,
        window: Window,
        wording: Wording,
        *,
        boat: str | None = None,
    ) -> bool:
        """Move an automatic event to a new window, if the calendar allows.

        `boat` is the sailor's usual boat now, if it changed. The sail only
        changes once its event has: if the calendar fails, it keeps its old
        window, so the move is tried again next time.
        """
        update = supports(entity, CalendarEntityFeature.UPDATE_EVENT)
        if not sail.uid or not (
            update or supports(entity, CalendarEntityFeature.DELETE_EVENT)
        ):
            return False
        moved = replace(
            sail,
            start=window.start,
            end=window.end,
            spot=spot,
            boat=boat or sail.boat,
            title=self._title(spot, wording),
            score=window.score,
            worse=False,
        )
        event = self._event(moved, wording)
        if update:
            await entity.async_update_event(
                sail.uid, event, recurrence_id=sail.recurrence_id
            )
            _take(sail, moved)
        else:
            # Deleting and adding again finish together even if the sync is
            # cancelled, as unloading SailCast does, so the day isn't left
            # without its event and taken for one someone took out.
            await asyncio.shield(
                self._async_replace(entity, sail, moved, sail.uid, event)
            )
            await self._async_learn_id(entity, sail)
        self._async_dismiss(sail)
        self.store.async_changed()
        return True

    async def _async_replace(
        self,
        entity: CalendarEntity,
        sail: PlannedSail,
        moved: PlannedSail,
        uid: str,
        event: dict[str, Any],
    ) -> None:
        """Move an event by deleting it and adding the new one.

        If the old event was deleted but the new one couldn't be added, the
        sail is forgotten without skipping its day, so the day's best window
        goes in again.
        """
        await entity.async_delete_event(uid, recurrence_id=sail.recurrence_id)
        # The old event is gone: the sail is its new window from here, with
        # no event ID until the new event is found.
        _take(sail, moved)
        sail.uid = sail.recurrence_id = None
        self.store.async_changed()
        try:
            await entity.async_create_event(**event)
        except BaseException:
            self.store.remove(sail.id)
            self._async_dismiss(sail)
            raise

    def _watch(self, now: datetime, wording: Wording) -> bool:
        """Notice planned sails whose forecast got worse, or better again."""
        changed = False
        for sail in self.store.planned:
            if sail.end <= now:
                continue
            status = sail_status(sail, self.results.data, now)
            if status.level is None or status.worse == sail.worse:
                continue
            sail.worse = status.worse
            changed = True
            if not sail.watch:
                continue
            if status.worse:
                self._async_notify(sail, status, wording)
            else:
                self._async_dismiss(sail)
        if changed:
            self.store.async_changed()
        return changed

    async def _async_create_event(
        self, entity: CalendarEntity, sail: PlannedSail, wording: Wording
    ) -> None:
        """Add a sail's event and keep the sail, then find it to learn its ID.

        Adding the event and keeping the sail finish together even if the
        sync is cancelled, as unloading SailCast does, so an event is never
        left in the calendar unwatched and added again.
        """
        event = self._event(sail, wording)

        async def _async_add() -> None:
            await entity.async_create_event(**event)
            self.store.add(sail)

        await asyncio.shield(_async_add())
        await self._async_learn_id(entity, sail)

    async def _async_learn_id(self, entity: CalendarEntity, sail: PlannedSail) -> None:
        """Find a sail's new event to learn its ID, or leave that for later."""
        try:
            events = await _async_events(self.hass, entity, sail, timedelta(minutes=1))
        except Exception as err:
            # Any calendar's error: the ID is learned when it's looked for again.
            _LOGGER.debug("Couldn't find %s in %s: %s", sail.id, sail.calendar, err)
            return
        if found := _find(events, sail):
            sail.uid, sail.recurrence_id = found.uid, found.recurrence_id
            self.store.async_changed()

    async def _async_delete_event(self, sail: PlannedSail) -> bool:
        """Delete a sail's event if its calendar allows, and say if it did."""
        entity = calendar_entity(self.hass, sail.calendar)
        if (
            entity is None
            or not sail.uid
            or not supports(entity, CalendarEntityFeature.DELETE_EVENT)
        ):
            return False
        try:
            await entity.async_delete_event(sail.uid, recurrence_id=sail.recurrence_id)
        except Exception as err:
            # Most likely deleted in the calendar app already, or the calendar
            # can't be reached; calendars raise errors of their own.
            _LOGGER.debug("Couldn't delete %s from %s: %s", sail.id, sail.calendar, err)
            return False
        return True

    async def _async_still_there(
        self, entity: CalendarEntity, sail: PlannedSail
    ) -> bool:
        """Return whether a sail's event is still in its calendar.

        An event whose ID wasn't learned when it was added gets it now, so
        it can be moved and taken out. A calendar that can't be read, with
        any error, is taken to still have it.
        """
        try:
            events = await _async_events(self.hass, entity, sail, LOOK_AROUND)
        except Exception as err:
            _LOGGER.debug("Couldn't read %s: %s", sail.calendar, err)
            return True
        if (found := _find(events, sail)) is None:
            return False
        if not sail.uid and found.uid:
            sail.uid, sail.recurrence_id = found.uid, found.recurrence_id
            self.store.async_changed()
        return True

    def _event(self, sail: PlannedSail, wording: Wording) -> dict[str, Any]:
        """Return a sail's event, as the calendar's create and update take it."""
        return {
            EVENT_START: dt_util.as_local(sail.start),
            EVENT_END: dt_util.as_local(sail.end),
            EVENT_SUMMARY: sail.title,
            EVENT_DESCRIPTION: self._describe(sail, wording),
            EVENT_LOCATION: self.profiles.spots[sail.spot].name,
        }

    def _title(self, spot: str, wording: Wording) -> str:
        return wording.text("event_title", spot=self.profiles.spots[spot].name)

    def _describe(self, sail: PlannedSail, wording: Wording) -> str:
        """Describe a sail's forecast as it is now, and how to find it again."""
        profiles = self.profiles
        sailor, boat = profiles.sailors[sail.sailor], profiles.boats[sail.boat]
        made = dt_util.utcnow()
        lines = [
            wording.text(
                "forecast_for",
                sailor=sailor.name,
                boat=boat.name,
                date=wording.date(made),
                time=wording.clock(made),
            )
        ]
        conditions = self.results.data.conditions.get(sail.spot)
        hours = (
            hours_between(conditions.hours, sail.start, sail.end) if conditions else []
        )
        if (summary := summarize(hours)) is not None:
            status = self.status(sail)
            if status.score is not None:
                lines.append(
                    wording.text(
                        "score", score=status.score, band=wording.band(status.score)
                    )
                )
            lines.append(
                wording.text(
                    "wind",
                    direction=wording.compass(summary.direction),
                    wind=wording.range(summary.wind_low, summary.wind_high),
                    gust=wording.number(summary.gust),
                )
            )
            if summary.waves is not None:
                lines.append(
                    wording.text("waves", waves=wording.heights(*summary.waves))
                )
        if conditions is not None:
            lines.extend(
                wording.current(
                    summarize_current(
                        hours, conditions.current_events, sail.start, sail.end
                    )
                )
            )
            lines.extend(
                wording.text(
                    "high_tide" if event.high else "low_tide",
                    time=wording.clock(event.time),
                )
                for event in conditions.tide_events
                if sail.start <= event.time <= sail.end
            )
            if day := next(
                (
                    day
                    for day in conditions.days
                    if day.date == self._local_date(sail.start)
                ),
                None,
            ):
                lines.append(wording.text("sunset", time=wording.clock(day.sunset)))
        lines.append(wording.text("check_again"))
        return wording.join(lines) + "\n\n" + wording.text("added_by", id=sail.id)

    @callback
    def _async_notify(
        self, sail: PlannedSail, status: SailStatus, wording: Wording
    ) -> None:
        """Tell everyone a planned sail's forecast got worse."""
        profiles = self.profiles
        sailor, spot = profiles.sailors[sail.sailor], profiles.spots[sail.spot]
        message = wording.text(
            "changed",
            sailor=sailor.name,
            spot=spot.name,
            date=wording.date(sail.start),
            start=wording.clock(sail.start),
            end=wording.clock(sail.end),
            level=wording.level(status.level or Level.CAUTION),
            score=status.score,
        )
        persistent_notification.async_create(
            self.hass,
            message,
            title=wording.text("changed_title"),
            notification_id=f"{DOMAIN}_{sail.id}",
        )
        self.hass.bus.async_fire(
            EVENT_PLANNED_SAIL_CHANGED,
            {
                "sailor": sailor.name,
                "spot": spot.name,
                "boat": profiles.boats[sail.boat].name,
                "start": sail.start.isoformat(),
                "end": sail.end.isoformat(),
                "calendar": sail.calendar,
                "title": sail.title,
                "rating": status.level.key if status.level is not None else None,
                "score": status.score,
                "automatic": sail.auto,
                "message": message,
            },
        )

    @callback
    def _async_dismiss(self, sail: PlannedSail) -> None:
        persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_{sail.id}")

    @callback
    def _async_signal(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    @staticmethod
    def _local_date(when: datetime) -> date:
        return dt_util.as_local(when).date()


async def _async_events(
    hass: HomeAssistant, entity: CalendarEntity, sail: PlannedSail, around: timedelta
) -> list[CalendarEvent]:
    """Return a calendar's events around a sail.

    Calendars are asked in local time, as Home Assistant's calendar does;
    Local Calendar finds nothing when asked in UTC.
    """
    return await entity.async_get_events(
        hass,
        dt_util.as_local(sail.start - around),
        dt_util.as_local(sail.end + around),
    )


def _find(events: Sequence[CalendarEvent], sail: PlannedSail) -> CalendarEvent | None:
    """Return a sail's event: the one with its ID, or with SailCast's in its text.

    The description's last line names the sail's ID in any language.
    """
    for event in events:
        if (sail.uid and event.uid == sail.uid) or sail.id in (event.description or ""):
            return event
    return None


def _frozen(day: date, now: datetime, zone: tzinfo) -> bool:
    """Return whether a day's automatic event stays put: from 6 PM the day before."""
    return now >= datetime.combine(day - timedelta(days=1), FREEZE_AT, zone)


def _take(sail: PlannedSail, moved: PlannedSail) -> None:
    """Give a sail its new window, spot, boat and title, and its forecast then."""
    sail.start, sail.end, sail.spot, sail.boat = (
        moved.start,
        moved.end,
        moved.spot,
        moved.boat,
    )
    sail.title, sail.score, sail.worse = moved.title, moved.score, moved.worse
