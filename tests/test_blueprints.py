"""Tests for the notification blueprints, run as automations."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import shutil
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.template import Template
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant.common import MockConfigEntry

BLUEPRINTS = Path(__file__).parent.parent / "blueprints" / "automation" / "sailcast"


@pytest.fixture
def phone(hass: HomeAssistant, tmp_path: Path) -> str:
    """Return a phone with the Home Assistant app, in a config folder of its own."""
    hass.config.config_dir = str(tmp_path)
    entry = MockConfigEntry(domain="mobile_app", title="Phone")
    entry.add_to_hass(hass)
    return (
        dr.async_get(hass)
        .async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("mobile_app", "phone")}
        )
        .id
    )


@pytest.fixture
def notified() -> Iterator[AsyncMock]:
    """Catch the notifications the app would get."""
    with patch(
        "homeassistant.components.mobile_app.device_action.async_call_action_from_config"
    ) as call:
        yield call


async def use_blueprint(hass: HomeAssistant, name: str, **inputs: Any) -> None:
    """Set up an automation from one of SailCast's blueprints."""
    folder = Path(hass.config.path("blueprints", "automation", "sailcast"))
    await hass.async_add_executor_job(_copy, name, folder)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "alias": name.removesuffix(".yaml"),
                "use_blueprint": {"path": f"sailcast/{name}", "input": inputs},
            }
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(f"automation.{name.removesuffix('.yaml')}") is not None


def _copy(name: str, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(BLUEPRINTS / name, folder / name)


def sent(notified: AsyncMock) -> list[tuple[str, str]]:
    """Return each notification's title and message."""
    found = []
    for call in notified.mock_calls:
        _hass, config, variables, _context = call.args
        title, message = (
            value.async_render(variables) if isinstance(value, Template) else value
            for value in (config["title"], config["message"])
        )
        found.append((str(title), str(message)))
    return found


async def test_planned_sail_changed(
    hass: HomeAssistant, phone: str, notified: AsyncMock
) -> None:
    """SailCast's own message reaches the phone, for the chosen sailor only."""
    await use_blueprint(
        hass, "planned_sail_changed.yaml", notify_device=phone, sailor="alex"
    )
    for sailor in ("Alex", "Sam"):
        hass.bus.async_fire(
            "sailcast_planned_sail_changed",
            {"sailor": sailor, "message": f"The forecast for {sailor}'s sail..."},
        )
    await hass.async_block_till_done()
    assert sent(notified) == [
        ("SailCast: forecast changed", "The forecast for Alex's sail...")
    ]


@pytest.mark.parametrize(
    "case",
    [
        (
            "calendar.sam_sailing",
            [
                (
                    "Sailing tomorrow",
                    "River: Keelboat: 2 PM to 4:56 PM, score 92 (great). "
                    "NW 6 to 8 kt, gusts to 17 kt.",
                )
            ],
        ),
        # Alex sails at weekends, so Tuesday brings nothing.
        ("calendar.alex_sailing", []),
    ],
)
async def test_windows_tomorrow(
    hass: HomeAssistant,
    phone: str,
    loaded: MockConfigEntry,
    notified: AsyncMock,
    case: tuple[str, list[tuple[str, str]]],
) -> None:
    """The evening before, each of tomorrow's windows is sent, one a line."""
    calendar, expected = case
    await use_blueprint(
        hass, "windows_tomorrow.yaml", calendar=calendar, notify_device=phone
    )
    for action in ("trigger", "turn_off"):
        # Turned off, the automation stops waiting for 7 PM.
        await hass.services.async_call(
            "automation",
            action,
            {"entity_id": "automation.windows_tomorrow"},
            blocking=True,
        )
    await hass.async_block_till_done()
    assert sent(notified) == expected


async def test_windows_tomorrow_without_a_forecast(
    hass: HomeAssistant,
    phone: str,
    loaded: MockConfigEntry,
    notified: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With the calendar unavailable, nothing is sent and nothing fails."""
    results = loaded.runtime_data.results
    results.last_update_success = False
    results.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get("calendar.sam_sailing").state == "unavailable"
    await use_blueprint(
        hass,
        "windows_tomorrow.yaml",
        calendar="calendar.sam_sailing",
        notify_device=phone,
    )
    for action in ("trigger", "turn_off"):
        await hass.services.async_call(
            "automation",
            action,
            {"entity_id": "automation.windows_tomorrow"},
            blocking=True,
        )
    await hass.async_block_till_done()
    assert sent(notified) == []
    assert "did not match any entities" not in caplog.text


async def test_great_window(
    hass: HomeAssistant, phone: str, notified: AsyncMock
) -> None:
    """A window is sent once it reaches the score, for the chosen sailor only."""
    await use_blueprint(
        hass, "great_window.yaml", notify_device=phone, score=80, sailor="alex"
    )
    for sailor, score, previous in (
        ("Alex", 85, None),
        # Already sent when it first reached 80.
        ("Alex", 88, 82),
        ("Alex", 81, 70),
        ("Alex", 75, None),
        ("Sam", 90, None),
    ):
        hass.bus.async_fire(
            "sailcast_window_found",
            {
                "sailor": sailor,
                "spot": "River",
                "boat": "Keelboat",
                "score": score,
                "previous_score": previous,
                "message": f"{sailor}: score {score}",
            },
        )
    await hass.async_block_till_done()
    assert sent(notified) == [
        ("Great sailing window", "Alex: score 85"),
        ("Great sailing window", "Alex: score 81"),
    ]


async def test_marine_warning(
    hass: HomeAssistant, phone: str, loaded: MockConfigEntry, notified: AsyncMock
) -> None:
    """Each new warning is sent with when it applies; one that changes isn't."""
    sensor = "binary_sensor.harbor_marine_warning"
    assert hass.states.get(sensor) is not None
    await use_blueprint(
        hass, "marine_warning.yaml", warning_sensor=sensor, notify_device=phone
    )

    def warning(event: str, start: str, end: str) -> dict[str, str]:
        return {
            "event": event,
            "start": f"2026-11-0{start}:00-08:00",
            "end": f"2026-11-0{end}:00-08:00",
        }

    gale = warning("Gale Warning", "3T15:00", "4T09:00")
    advisory = warning("Small Craft Advisory", "4T09:00", "4T21:00")
    for state, warnings in (
        ("off", []),
        ("off", [gale]),
        # The gale lasting longer isn't news; the advisory is.
        ("on", [gale | {"end": "2026-11-04T12:00:00-08:00"}, advisory]),
        # While SailCast starts again, nothing is new.
        ("unavailable", []),
        ("on", [advisory, warning("Storm Warning", "5T03:00", "5T09:00")]),
    ):
        hass.states.async_set(sensor, state, {"zone": "PZZ740", "warnings": warnings})
        await hass.async_block_till_done()
    assert sent(notified) == [
        ("Marine warning", "Gale Warning at Harbor, Tue 15:00 to Wed 09:00"),
        ("Marine warning", "Small Craft Advisory at Harbor, Wed 09:00 to Wed 21:00"),
    ]


@pytest.mark.parametrize(
    "case",
    [
        # Tuesday's gusts at the harbor build to 16.7 kt at 4 PM.
        (
            14,
            [
                (
                    "Strong gusts tomorrow",
                    "Harbor: gusts to 17 kt around 16:00, and 14 kt or more "
                    "between 13:00 and 17:00.",
                )
            ],
        ),
        (20, []),
    ],
)
async def test_gusts_tomorrow(
    hass: HomeAssistant,
    phone: str,
    loaded: MockConfigEntry,
    notified: AsyncMock,
    case: tuple[int, list[tuple[str, str]]],
) -> None:
    """The evening before, tomorrow's strongest daylight gusts over the mark."""
    gust, expected = case
    await use_blueprint(
        hass,
        "gusts_tomorrow.yaml",
        spot="Harbor",
        sailor="Alex",
        gust=gust,
        notify_device=phone,
    )
    for action in ("trigger", "turn_off"):
        await hass.services.async_call(
            "automation",
            action,
            {"entity_id": "automation.gusts_tomorrow"},
            blocking=True,
        )
    await hass.async_block_till_done()
    assert sent(notified) == expected
