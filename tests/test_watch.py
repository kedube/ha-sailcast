"""Tests for the news of a sailing window that's new or better."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from custom_components.sailcast.scoring import Window
from custom_components.sailcast.watch import EVENT_WINDOW_FOUND, WindowWatch
from custom_components.sailcast.wording import Wording

from .conftest import RECORDED

SATURDAY = datetime.fromisoformat("2026-11-07T21:00:00+00:00")


def window(score: int, start: datetime = SATURDAY, hours: int = 3) -> Window:
    """Return a window with a score."""
    return Window(start, start + timedelta(hours=hours), float(score), hours)


def results(*windows: Window) -> Any:
    """Return Alex's results at the river in the keelboat, with some windows."""
    boat = SimpleNamespace(
        boat=SimpleNamespace(id="boat_keelboat", name="Keelboat"),
        days=[SimpleNamespace(windows=list(windows))],
    )
    outlook = SimpleNamespace(
        sailor=SimpleNamespace(id="sailor_alex", name="Alex"),
        spot=SimpleNamespace(id="spot_river", name="River"),
        boats=[boat],
    )
    return SimpleNamespace(outlooks={("sailor_alex", "spot_river"): outlook})


async def test_new_and_better_windows(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A window is news when it scores higher than any seen there before.

    The first results are only noted. After that, a window that's new or
    better is announced with the best score seen there before, once, however
    its score moves up and down afterwards.
    """
    freezer.move_to(RECORDED)
    found = async_capture_events(hass, EVENT_WINDOW_FOUND)
    watch = WindowWatch(hass)
    watch.async_check(results(window(70)), None)
    await hass.async_block_till_done()
    assert found == []
    watch.async_check(results(window(70)), None)
    later = window(65, SATURDAY + timedelta(days=1))
    watch.async_check(results(window(82), later), None)
    await hass.async_block_till_done()
    assert [(event.data["score"], event.data["previous_score"]) for event in found] == [
        (82, 70),
        (65, None),
    ]
    assert found[0].data == {
        "sailor": "Alex",
        "spot": "River",
        "boat": "Keelboat",
        "start": "2026-11-07T21:00:00+00:00",
        "end": "2026-11-08T00:00:00+00:00",
        "score": 82,
        "previous_score": 70,
        "message": found[0].data["message"],
    }
    # Down and back up again isn't news; only a new best is.
    watch.async_check(results(window(78), later), None)
    watch.async_check(results(window(82), later), None)
    watch.async_check(results(window(86, SATURDAY + timedelta(hours=1)), later), None)
    await hass.async_block_till_done()
    assert [event.data["score"] for event in found] == [82, 65, 86]


async def test_late_forecast_only_noted(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A forecast that comes after SailCast starts has its windows only noted."""
    freezer.move_to(RECORDED)
    found = async_capture_events(hass, EVENT_WINDOW_FOUND)
    watch = WindowWatch(hass)
    # No forecast yet, so no outlooks at all.
    watch.async_check(SimpleNamespace(outlooks={}), None)
    watch.async_check(results(window(70)), None)
    await hass.async_block_till_done()
    assert found == []
    watch.async_check(results(window(82)), None)
    await hass.async_block_till_done()
    assert [(event.data["score"], event.data["previous_score"]) for event in found] == [
        (82, 70)
    ]


async def test_small_changes_dont_pile_up(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A window whose average moves a little each update is kept once."""
    freezer.move_to(RECORDED)
    watch = WindowWatch(hass)
    for step in range(200):
        moving = Window(SATURDAY, SATURDAY + timedelta(hours=3), 70 + step / 1000, 3)
        watch.async_check(results(moving), None)
    assert [len(spans) for spans in watch._seen.values()] == [1]


async def test_message_in_home_assistant_language(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """The message reads like the calendar's, with the spot, boat and date."""
    found = async_capture_events(hass, EVENT_WINDOW_FOUND)
    watch = WindowWatch(hass)
    wording = await Wording.async_load(hass)
    watch.async_check(results(), wording)
    watch.async_check(results(window(85)), wording)
    await hass.async_block_till_done()
    (event,) = found
    assert event.data["message"] == (
        "River in the Keelboat, Saturday, Nov 7: 1 PM to 4 PM, score 85 (great)."
    )
