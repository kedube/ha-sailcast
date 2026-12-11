"""Tests for sailors' outlooks: which hours count, and boats with lights."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.sailcast.outlook import BoatOutlook, SpotConditions, outlook
from custom_components.sailcast.profiles import (
    ALL_DAY,
    Boat,
    Hours,
    Sailor,
    SizeClass,
    Skill,
    Spot,
    WaterType,
)
from custom_components.sailcast.providers import TideEvent, Tides
from custom_components.sailcast.timeline import Daylight, Hour, daylight
from custom_components.sailcast.week import week

from .conftest import HARBOR_POINT

ZONE = ZoneInfo("America/Los_Angeles")
# A Saturday in San Diego, with sunrise at 6:10 AM and sunset at 4:50 PM.
DAY = Daylight(
    date(2026, 11, 7),
    datetime(2026, 11, 7, 14, 10, tzinfo=UTC),
    datetime(2026, 11, 8, 0, 50, tzinfo=UTC),
    ZONE,
)
SPOT = Spot(
    id="spot_harbor",
    name="Harbor",
    latitude=HARBOR_POINT[0],
    longitude=HARBOR_POINT[1],
    radius=10_000,
    water_type=WaterType.OPEN_COAST,
)
LIT = Boat(
    id="boat_lit", name="Lit", size_class=SizeClass.CRUISER, length=10.4, lights=True
)
UNLIT = Boat(id="boat_unlit", name="Unlit", size_class=SizeClass.CRUISER, length=10.4)
BOATS = {LIT.id: LIT, UNLIT.id: UNLIT}


def at(hour: int, minute: int = 0) -> datetime:
    """Return a local time on the Saturday; 24 is the midnight that ends it."""
    return datetime(2026, 11, 7, tzinfo=ZONE) + timedelta(hours=hour, minutes=minute)


def conditions() -> SpotConditions:
    """Return the Saturday's 24 hours: steady, mild and good for a cruiser."""
    hours = []
    for index in range(24):
        start = at(index).astimezone(UTC)
        hours.append(
            Hour(
                start=start,
                daylight=DAY.covers(start),
                wind=12.0,
                gust=14.0,
                wind_direction=270.0,
                temperature=18.0,
                visibility=20_000.0,
                # Waves that aren't known rate at best caution.
                wave_height=0.3,
            )
        )
    return SpotConditions(spot=SPOT, hours=tuple(hours), days=(DAY,))


def sailor(start: str | None = None, end: str | None = None) -> Sailor:
    """Return a sailor free on Saturdays, between the times given."""
    return Sailor(
        id="sailor_alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=(LIT.id, UNLIT.id),
        week={"sat": (Hours(start, end),)},
    )


def spans(boat: BoatOutlook) -> list[tuple[datetime, datetime]]:
    """Return when a boat's windows on the Saturday start and end."""
    return [(window.start, window.end) for window in boat.days[0].windows]


def test_lights_count_every_hour() -> None:
    """With navigation lights, hours after dark count, so windows run past sunset."""
    lit, unlit = outlook(sailor(), conditions(), BOATS).boats
    assert all(item.score is not None and item.available for item in lit.hours)
    assert [item.score is not None for item in unlit.hours] == [
        item.hour.daylight for item in unlit.hours
    ]
    assert spans(lit) == [(at(0), at(24))]
    # Without lights, a missing start or end still means sunrise or sunset.
    assert spans(unlit) == [(DAY.sunrise, DAY.sunset)]


def test_sailing_times_still_apply_with_lights() -> None:
    """The sailor's own times limit a lit boat, before sunrise and after sunset."""
    lit, unlit = outlook(sailor("18:00:00", "22:00:00"), conditions(), BOATS).boats
    assert spans(lit) == [(at(18), at(22))]
    assert spans(unlit) == []

    lit, unlit = outlook(sailor("04:00:00", "09:00:00"), conditions(), BOATS).boats
    assert spans(lit) == [(at(4), at(9))]
    assert spans(unlit) == [(DAY.sunrise, at(9))]


def test_week_counts_the_evening_with_lights() -> None:
    """After sunset the panel still has a window for a boat with lights."""
    found = outlook(sailor(), conditions(), BOATS)
    now = at(17).astimezone(UTC)
    lit = week(found, found.boats[0], conditions(), now)
    unlit = week(found, found.boats[1], conditions(), now)

    assert (lit["lights"], unlit["lights"]) == (True, False)
    evening = lit["days"][0]
    assert not evening["over"]
    assert [(item["start"], item["end"]) for item in evening["windows"]] == [
        (now.isoformat(), at(24).astimezone(UTC).isoformat())
    ]
    assert unlit["days"][0]["over"]
    assert unlit["days"][0]["windows"] == []


def test_each_day_has_its_own_hours() -> None:
    """Windows follow the hours of the day of the week they fall on."""
    weekly = Sailor(
        id="sailor_alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=(LIT.id, UNLIT.id),
        week={"fri": (Hours("17:00:00"),), "sat": (Hours("09:00:00", "12:00:00"),)},
    )
    lit, unlit = outlook(weekly, conditions(), BOATS).boats
    assert spans(lit) == spans(unlit) == [(at(9), at(12))]
    assert weekly.days == ("fri", "sat")


def test_a_window_in_each_stretch() -> None:
    """With a break in the day, each stretch of hours has its own window."""
    split = Sailor(
        id="sailor_alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=(LIT.id, UNLIT.id),
        week={
            "sat": (Hours("09:00:00", "11:00:00"), Hours("15:00:00", "19:00:00")),
        },
    )
    found = outlook(split, conditions(), BOATS)
    lit, unlit = found.boats
    assert spans(lit) == [(at(9), at(11)), (at(15), at(19))]
    # Without lights, the evening stretch ends at sunset, leaving less than
    # the two hours a window needs.
    assert spans(unlit) == [(at(9), at(11))]
    assert [item.available for item in lit.hours] == [
        hour in (9, 10, 15, 16, 17, 18) for hour in range(24)
    ]
    page = week(found, lit, conditions(), at(5).astimezone(UTC))
    assert page["days"][0]["hours"] == [
        {"start": "09:00:00", "end": "11:00:00"},
        {"start": "15:00:00", "end": "19:00:00"},
    ]


def test_hours_set_for_a_date_come_first() -> None:
    """A date's hours beat the weekday's: free all day, not sailing, or set hours."""
    usual = sailor("09:00:00", "12:00:00")
    # Free all day: sunrise to sunset, or every hour in a boat with lights.
    lit, unlit = outlook(usual, conditions(), BOATS, {DAY.date: ALL_DAY}).boats
    assert spans(lit) == [(at(0), at(24))]
    assert spans(unlit) == [(DAY.sunrise, DAY.sunset)]
    # Not sailing.
    lit, unlit = outlook(usual, conditions(), BOATS, {DAY.date: None}).boats
    assert spans(lit) == spans(unlit) == []
    # Hours of their own.
    changed = {DAY.date: (Hours("13:00:00", "16:00:00"),)}
    lit, unlit = outlook(usual, conditions(), BOATS, changed).boats
    assert spans(lit) == spans(unlit) == [(at(13), at(16))]
    # Or several stretches.
    split = {DAY.date: (Hours("06:00:00", "08:00:00"), Hours("13:00:00", "16:00:00"))}
    lit, unlit = outlook(usual, conditions(), BOATS, split).boats
    assert spans(lit) == [(at(6), at(8)), (at(13), at(16))]
    # Without lights, sunrise to 8 is less than the two hours a window needs.
    assert spans(unlit) == [(at(13), at(16))]
    # A change for another date leaves this one alone.
    lit, unlit = outlook(usual, conditions(), BOATS, {date(2026, 11, 8): None}).boats
    assert spans(unlit) == [(at(9), at(12))]


def test_a_day_off() -> None:
    """A day they don't usually sail gets windows once they're free that date."""
    sundays = Sailor(
        id="sailor_alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=(UNLIT.id,),
        week={"sun": ALL_DAY},
    )
    assert spans(outlook(sundays, conditions(), BOATS).boats[0]) == []
    found = outlook(sundays, conditions(), BOATS, {DAY.date: ALL_DAY})
    assert spans(found.boats[0]) == [(DAY.sunrise, DAY.sunset)]

    page = week(found, found.boats[0], conditions(), at(5).astimezone(UTC))
    assert page["days"][0]["hours"] == [{"start": None, "end": None}]
    assert page["days"][0]["changed"] is True
    usual = outlook(sundays, conditions(), BOATS)
    page = week(usual, usual.boats[0], conditions(), at(5).astimezone(UTC))
    assert page["days"][0]["hours"] is None
    assert page["days"][0]["changed"] is False


def test_no_windows_in_the_arctic_dark() -> None:
    """In Bodø in December, a boat without lights gets no window after dark."""
    oslo = ZoneInfo("Europe/Oslo")
    day = daylight(67.28, 14.40, date(2026, 12, 10), oslo)
    midnight = datetime(2026, 12, 10, tzinfo=oslo).astimezone(UTC)
    hours = tuple(
        Hour(
            start=midnight + timedelta(hours=index),
            daylight=day.covers(midnight + timedelta(hours=index)),
            wind=12.0,
            gust=14.0,
            wind_direction=270.0,
            temperature=4.0,
            visibility=20_000.0,
            wave_height=0.3,
        )
        for index in range(24)
    )
    bodo = SpotConditions(spot=SPOT, hours=hours, days=(day,))
    thursdays = Sailor(
        id="sailor_alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=(LIT.id, UNLIT.id),
        week={"thu": ALL_DAY},
    )
    lit, unlit = outlook(thursdays, bodo, BOATS).boats
    assert spans(lit) == [(midnight, midnight + timedelta(days=1))]
    assert sum(item.hour.daylight for item in unlit.hours) <= 2
    assert all(end - start <= timedelta(hours=2) for start, end in spans(unlit))


def tidal(datum: str = "MLLW") -> SpotConditions:
    """Return the Saturday with a low tide at noon, at a spot 0.5 m deep."""
    base = conditions()
    hours = tuple(
        Hour(
            **{name: getattr(hour, name) for name in hour.__slots__}
            | {"tide_height": abs(index - 12) * 0.2}
        )
        for index, hour in enumerate(base.hours)
    )
    spot = Spot(
        **{name: getattr(SPOT, name) for name in SPOT.__slots__} | {"depth": 0.5}
    )
    return SpotConditions(
        spot=spot,
        hours=hours,
        days=base.days,
        tides=Tides("9410170", (), datum=datum),
    )


def test_too_shallow_for_a_deep_boat() -> None:
    """Around low tide a 1.6 m draft has too little water; without a draft, any."""
    deep = Boat(
        id="boat_deep",
        name="Deep",
        size_class=SizeClass.CRUISER,
        length=10.4,
        draft=1.6,
    )
    crew = Sailor(
        id="sailor_alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=(deep.id, UNLIT.id),
        week={"sat": ALL_DAY},
    )
    found = outlook(crew, tidal(), {deep.id: deep, UNLIT.id: UNLIT})
    by_boat = {item.boat.id: item for item in found.boats}
    # 0.5 m deep, a 1.6 m draft and the 0.3 m margin need the tide above
    # 1.4 m: from 5 AM to 7 PM it isn't, so the only windows would be in the
    # dark, which an unlit boat can't use. The 4 AM hour starts with enough
    # but ends without; the 8 PM hour starts with enough and the tide rises.
    levels = [item.rating.level.key for item in by_boat[deep.id].hours]
    assert levels[12] == "not_recommended"
    assert levels[4] == levels[5] == levels[19] == "not_recommended"
    assert levels[3] == levels[20] == "good"
    assert "too_shallow" in [
        reason.key for reason in by_boat[deep.id].hours[12].rating.reasons
    ]
    assert spans(by_boat[deep.id]) == []
    assert spans(by_boat[UNLIT.id]) != []
    # The sizes' own ratings don't know any boat's draft.
    assert found.sizes[SizeClass.CRUISER][12].level.key == "good"


def test_shallow_until_the_hour_ends() -> None:
    """An hour needs enough water until it ends, and through a low tide inside it."""
    deep = Boat(
        id="boat_deep",
        name="Deep",
        size_class=SizeClass.CRUISER,
        length=10.4,
        draft=1.6,
    )
    crew = Sailor(
        id="sailor_alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=(deep.id,),
        week={"sat": ALL_DAY},
    )
    falling = tidal()
    # The tide falls from 1.6 m at 4 AM to 1.4 m at 5 AM, over 0.5 m of depth.
    assert falling.water(falling.hours[4]) == pytest.approx(0.5 + 1.4)
    # At 8 PM it rises from 1.6 m, but a low of 1.3 m at 8:30 leaves 1.8 m of
    # water, under the 1.6 m draft and the margin.
    hour = falling.hours[20]
    low = TideEvent(hour.start + timedelta(minutes=30), 1.3, high=False)
    dipping = dataclasses.replace(falling, tide_events=(low,))
    assert dipping.water(hour) == pytest.approx(0.5 + 1.3)
    found = outlook(crew, dipping, {deep.id: deep})
    assert found.boats[0].hours[20].rating.level.key == "not_recommended"
    assert found.boats[0].hours[21].rating.level.key == "good"


def test_depth_needs_a_chart_datum() -> None:
    """Heights above mean sea level or NAP can't say how much water a depth has."""
    deep = Boat(
        id="boat_deep",
        name="Deep",
        size_class=SizeClass.CRUISER,
        length=10.4,
        draft=1.6,
    )
    crew = Sailor(
        id="sailor_alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=(deep.id,),
        week={"sat": ALL_DAY},
    )
    for datum in ("MSL", "NAP"):
        found = outlook(crew, tidal(datum), {deep.id: deep})
        assert found.boats[0].hours[12].rating.level.key == "good"
    assert tidal().water(tidal().hours[12]) == 0.5
    assert tidal("NAP").water(tidal().hours[12]) is None
