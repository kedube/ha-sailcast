"""Lightning near a spot, from your own lightning sensor.

A spot can take a sensor that gives the distance to the latest strike, such
as Blitzortung's "Lightning distance", a WeatherFlow Tempest's "Lightning
last distance" or an Ecowitt station's "Lightning distance". A strike is the
sensor changing to a distance (see `strike`). One within 10 miles is kept for
every spot that uses the sensor, and the results are worked out again at
once: the rating makes the hours until 30 minutes after it dangerous (see
nowcast.lightning). They're worked out again just after that half hour, so
the danger ends on time. Strikes are saved with what SailCast keeps about its
sources (coordinator.Saved), so a reload or restart within the half hour
keeps them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
import math
from typing import Any, Final

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfLength,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import DistanceConverter

from .limits import LIGHTNING_CLEAR, LIGHTNING_DISTANCE
from .nowcast import Strike
from .profiles import LIGHTNING, Spot

# The results are worked out again this long after a strike's half hour ends.
CLEAR_DELAY: Final = timedelta(seconds=5)
# A sensor unknown for less than this before showing a distance is taken to
# be starting up and showing its last strike, as a Tempest's or an Ecowitt
# station's can, rather than reporting a new one.
SETTLE: Final = timedelta(minutes=5)


def strike(old: State | None, new: State | None) -> Strike | None:
    """Return the strike a lightning sensor's change reports, if it reports one.

    Only a change to a distance counts, from a state that was there and
    available: Blitzortung's first strike changes it from unknown, where it
    stays until a strike. A sensor that appears when Home Assistant starts,
    comes back from being unavailable, or was unknown only for a moment, may
    be showing an old strike, so none of these counts. The distance is
    converted from the sensor's unit (km without one), and the strike is
    timed by when the state was written.
    """
    if old is None or new is None or old.state == STATE_UNAVAILABLE:
        return None
    if old.state == STATE_UNKNOWN and new.last_updated - old.last_changed < SETTLE:
        return None
    try:
        distance = float(new.state)
        # "nan" and "inf" read as numbers, but aren't distances.
        if not math.isfinite(distance) or distance < 0:
            return None
        km = DistanceConverter.convert(
            distance,
            new.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or UnitOfLength.KILOMETERS,
            UnitOfLength.KILOMETERS,
        )
    except HomeAssistantError, ValueError:
        return None
    return Strike(km, new.last_updated)


def close(strike: Strike) -> bool:
    """Return whether a strike is within 10 miles."""
    return math.isfinite(strike.distance) and strike.distance <= LIGHTNING_DISTANCE


def counts(strike: Strike, now: datetime) -> bool:
    """Return whether a strike still makes the hours dangerous: for half an hour."""
    return strike.time + LIGHTNING_CLEAR > now


@dataclass
class Strikes:
    """Each spot's latest lightning strike within 10 miles, by spot ID.

    A strike further away is never kept, so it can't replace a close one. A
    strike stops counting 30 minutes after it, and is then forgotten.
    `on_change` is told whenever one is kept or forgotten.
    """

    by_spot: dict[str, Strike] = field(default_factory=dict)
    on_change: Callable[[], None] | None = field(
        default=None, repr=False, compare=False
    )

    def add(self, spot: str, strike: Strike) -> bool:
        """Keep a close strike as a spot's latest, and return whether it was kept."""
        kept = self.by_spot.get(spot)
        if not close(strike) or (kept is not None and kept.time > strike.time):
            return False
        self.by_spot[spot] = strike
        self._changed()
        return True

    def get(self, spot: str, now: datetime) -> Strike | None:
        """Return a spot's latest close strike, while it still counts."""
        strike = self.by_spot.get(spot)
        return strike if strike is not None and counts(strike, now) else None

    def forget_old(self, now: datetime) -> None:
        """Forget the strikes that no longer count."""
        old = [spot for spot, item in self.by_spot.items() if not counts(item, now)]
        for spot in old:
            del self.by_spot[spot]
        if old:
            self._changed()

    def as_data(self, now: datetime) -> dict[str, dict[str, Any]]:
        """Return the strikes that still count, ready to save."""
        return {
            spot: {"distance": item.distance, "time": item.time.isoformat()}
            for spot, item in self.by_spot.items()
            if counts(item, now)
        }

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()


class LightningWatch:
    """Watches every spot's lightning sensor while SailCast is loaded.

    `refresh` works the results out again: at once after a close strike,
    and again just after the strike's half hour, so the danger ends on time.
    A strike kept from before a reload or restart gets its later refresh too.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        spots: Iterable[Spot],
        strikes: Strikes,
        refresh: Callable[[], None],
    ) -> None:
        """Set up the watch; async_start starts it."""
        self.hass = hass
        self.spots = tuple(spots)
        self.strikes = strikes
        self.refresh = refresh
        # The spots each lightning sensor is at, by entity ID.
        self.users: dict[str, list[str]] = {}
        for spot in self.spots:
            if entity_id := spot.sensors.get(LIGHTNING):
                self.users.setdefault(entity_id, []).append(spot.id)
        # The refresh due when each spot's strike is over, to cancel.
        self._clears: dict[str, CALLBACK_TYPE] = {}
        self._stop_watching: CALLBACK_TYPE | None = None

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start watching, and return the function that stops it."""
        now = dt_util.utcnow()
        for spot in self.spots:
            if (kept := self.strikes.get(spot.id, now)) is not None:
                self._async_clear_later(spot.id, kept)
        self._stop_watching = async_track_state_change_event(
            self.hass, list(self.users), self._async_changed
        )
        return self.async_stop

    @callback
    def async_stop(self) -> None:
        """Stop watching the sensors, and cancel the refreshes due."""
        if self._stop_watching:
            self._stop_watching()
            self._stop_watching = None
        for cancel in self._clears.values():
            cancel()
        self._clears.clear()

    @callback
    def _async_changed(self, event: Event[EventStateChangedData]) -> None:
        """Keep a close strike for the sensor's spots, and refresh at once."""
        found = strike(event.data["old_state"], event.data["new_state"])
        if found is None:
            return
        kept = [
            spot
            for spot in self.users.get(event.data["entity_id"], ())
            if self.strikes.add(spot, found)
        ]
        for spot in kept:
            self._async_clear_later(spot, found)
        if kept:
            self.refresh()

    @callback
    def _async_clear_later(self, spot: str, kept: Strike) -> None:
        """Refresh just after a spot's strike is over, instead of any earlier one's."""
        if cancel := self._clears.pop(spot, None):
            cancel()
        self._clears[spot] = async_track_point_in_utc_time(
            self.hass,
            partial(self._async_cleared, spot),
            kept.time + LIGHTNING_CLEAR + CLEAR_DELAY,
        )

    @callback
    def _async_cleared(self, spot: str, _now: datetime) -> None:
        """Forget strikes that are over, and work the results out again."""
        self._clears.pop(spot, None)
        self.strikes.forget_old(dt_util.utcnow())
        self.refresh()
