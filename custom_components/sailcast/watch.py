"""News for automations: a sailing window that's new, or better than before.

After each forecast update SailCast compares each sailor's windows, at every
spot and in each of their boats, with every window it has seen there before,
and fires `sailcast_window_found` for one that scores higher than any that
overlapped it. The event carries that best earlier score, so a blueprint can
pick the windows that have just reached the score it asks for, once each,
however much a score moves up and down around it. The first results after
SailCast starts are only noted, so a restart or a settings change doesn't
announce every window again.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .outlook import Results
from .scoring import Window
from .wording import Wording

EVENT_WINDOW_FOUND: Final = "sailcast_window_found"


class WindowWatch:
    """The windows seen so far, by sailor, spot and boat, until they end."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Start with nothing seen."""
        self.hass = hass
        self._seen: dict[tuple[str, str, str], list[Window]] | None = None

    @callback
    def async_check(self, results: Results, wording: Wording | None) -> None:
        """Note the windows now, and announce each that's new or better."""
        now = dt_util.utcnow()
        first = self._seen is None
        seen = self._seen or {}
        for outlook in results.outlooks.values():
            for boat in outlook.boats:
                key = (outlook.sailor.id, outlook.spot.id, boat.boat.id)
                before = [window for window in seen.get(key, []) if window.end > now]
                windows = [
                    window
                    for day in boat.days
                    for window in day.windows
                    if window.end > now
                ]
                for window in windows:
                    best = _best(before, window)
                    if first or (best is not None and best >= window.score):
                        continue
                    self.hass.bus.async_fire(
                        EVENT_WINDOW_FOUND,
                        {
                            "sailor": outlook.sailor.name,
                            "spot": outlook.spot.name,
                            "boat": boat.boat.name,
                            "start": window.start.isoformat(),
                            "end": window.end.isoformat(),
                            "score": window.score,
                            "previous_score": best,
                            "message": _message(
                                wording, outlook.spot.name, boat.boat.name, window
                            ),
                        },
                    )
                seen[key] = before + [
                    window for window in windows if window not in before
                ]
        self._seen = seen


def _best(windows: list[Window], window: Window) -> int | None:
    """Return the best score of the windows that overlap one, if any do."""
    return max(
        (
            other.score
            for other in windows
            if other.start < window.end and other.end > window.start
        ),
        default=None,
    )


def _message(wording: Wording | None, spot: str, boat: str, window: Window) -> str:
    """Return the window in Home Assistant's language, as the calendar has it."""
    if wording is None:
        return f"{spot}: {boat}: {_iso(window.start)} to {_iso(window.end)}"
    return wording.text(
        "window_found",
        spot=spot,
        boat=boat,
        date=wording.date(window.start),
        window=wording.text(
            "window",
            start=wording.clock(window.start),
            end=wording.clock(window.end),
            score=window.score,
            band=wording.band(window.score),
        ),
    )


def _iso(when: datetime) -> str:
    return dt_util.as_local(when).isoformat(timespec="minutes")
