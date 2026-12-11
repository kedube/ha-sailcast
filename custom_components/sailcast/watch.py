"""News for automations: a sailing window that's new, or better than before.

After each forecast update SailCast compares each sailor's windows, at every
spot and in each of their boats, with every window it has seen there before,
and fires `sailcast_window_found` for one that scores higher than any that
overlapped it. The event carries that best earlier score, so a blueprint can
pick the windows that have just reached the score it asks for, once each,
however much a score moves up and down around it. The first windows of each
sailor, spot and boat are only noted, so a restart, a settings change or a
forecast that comes late doesn't announce every window again. Only each
span's best score is kept, so the forecast's small changes each hour don't
pile up.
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

type Span = tuple[datetime, datetime]


class WindowWatch:
    """The windows seen so far, by sailor, spot and boat, until they end."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Start with nothing seen."""
        self.hass = hass
        # The best score seen for each window's start and end.
        self._seen: dict[tuple[str, str, str], dict[Span, int]] = {}

    @callback
    def async_check(self, results: Results, wording: Wording | None) -> None:
        """Note the windows now, and announce each that's new or better."""
        now = dt_util.utcnow()
        seen = self._seen
        for outlook in results.outlooks.values():
            for boat in outlook.boats:
                key = (outlook.sailor.id, outlook.spot.id, boat.boat.id)
                first = key not in seen
                before = {
                    span: best
                    for span, best in seen.get(key, {}).items()
                    if span[1] > now
                }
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
                for window in windows:
                    span = (window.start, window.end)
                    before[span] = max(window.score, before.get(span, window.score))
                seen[key] = before


def _best(seen: dict[Span, int], window: Window) -> int | None:
    """Return the best score of the windows that overlap one, if any do."""
    return max(
        (
            best
            for (start, end), best in seen.items()
            if start < window.end and end > window.start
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
