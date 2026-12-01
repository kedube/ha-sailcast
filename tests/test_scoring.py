"""Tests for scores, sailing windows and confidence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import product
import math
from random import Random
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.sailcast.limits import Level
from custom_components.sailcast.profiles import (
    Comfort,
    Hours,
    RainTolerance,
    SizeClass,
    Skill,
)
from custom_components.sailcast.rating import Rating, rate
from custom_components.sailcast.scoring import (
    Band,
    Confidence,
    Slot,
    Window,
    band,
    best_window,
    confidence,
    day_score,
    find_windows,
    ideal_wind,
    is_available,
    score,
    steady_level,
)
from custom_components.sailcast.timeline import Hour

DAY = datetime(2026, 11, 7, tzinfo=ZoneInfo("America/Los_Angeles"))
GOOD = Rating(Level.GOOD)
D, K, C, L = (
    SizeClass.DINGHY,
    SizeClass.SMALL_KEELBOAT,
    SizeClass.CRUISER,
    SizeClass.LARGE_CRUISER,
)
BEG, INT, ADV = Skill.BEGINNER, Skill.INTERMEDIATE, Skill.ADVANCED


def hour(wind: float, gust: float | None = None, **values: Any) -> Hour:
    """Return a mild, clear hour with the given wind and anything else."""
    defaults: dict[str, Any] = {
        "start": datetime(2026, 11, 7, 18, tzinfo=UTC),
        "daylight": True,
        "wind": wind,
        "gust": wind + 2 if gust is None else gust,
        "wind_direction": 270.0,
        "temperature": 18.0,
        "visibility": 20_000.0,
        "wave_height": 0.1,
    }
    return Hour(**(defaults | values))


@pytest.mark.parametrize(
    ("size", "ranges"),
    [
        (D, ((5, 10), (5, 14), (5, 14))),
        (K, ((7, 10), (7, 16), (7, 17))),
        (C, ((8, 10), (8, 16), (8, 20))),
        (L, ((8, 10), (8, 16), (8, 22))),
    ],
)
def test_ideal_wind(size: SizeClass, ranges: tuple[tuple[int, int], ...]) -> None:
    """Ideal ranges match the plan's table."""
    assert tuple(ideal_wind(size, skill) for skill in (BEG, INT, ADV)) == ranges


@pytest.mark.parametrize(
    ("conditions", "expected"),
    [
        (hour(10), 100),
        (hour(5), 68),
        (hour(10, 20), 91),
        (hour(10, wave_height=0.9144), 85),
        (hour(10, rain_chance=50.0), 83),
        (hour(10, temperature=5.0), 89),
        (hour(10, visibility=3_000.0), 85),
        (hour(10, visibility=1_500.0), 70),
    ],
    ids=["ideal", "light", "gusty", "waves", "rain", "cold", "haze", "fog"],
)
def test_score(conditions: Hour, expected: int) -> None:
    """Points come off for light air, gusts, waves, rain, cold and haze."""
    assert score(conditions, K, INT, GOOD) == expected


def test_score_above_the_ideal_range() -> None:
    """Past the ideal range, the score falls toward the limit."""
    # An advanced sailor's range tops out at 17 kt; the boat is dangerous at 25.
    assert score(hour(21), K, ADV, GOOD) == 70
    # Past a beginner's limit the score drops fast.
    assert score(hour(11), K, BEG, GOOD) == 40


@pytest.mark.parametrize(
    "conditions",
    [
        hour(math.nan),
        hour(math.inf),
        hour(10, rain_chance=math.nan),
        hour(10, temperature=-math.inf),
    ],
    ids=["nan_wind", "endless_wind", "nan_rain", "endless_cold"],
)
def test_values_that_arent_numbers_score_nothing(conditions: Hour) -> None:
    """A NaN or infinite value scores 0 rather than failing."""
    assert score(conditions, K, INT, GOOD) == 0


@pytest.mark.parametrize(
    ("level", "cap"),
    [
        (Level.GOOD, 100),
        (Level.CAUTION, 55),
        (Level.NOT_RECOMMENDED, 25),
        (Level.DANGEROUS, 0),
    ],
)
def test_rating_caps_the_score(level: Level, cap: int) -> None:
    """A caution hour can't score above 55, so it never joins a window."""
    assert score(hour(10), K, INT, Rating(level)) == cap


def test_higher_skill_never_scores_lower() -> None:
    """Over a grid of conditions, scores never drop as skill goes up."""
    for wind, spread, size in product(range(0, 34), (1, 6, 11), SizeClass):
        conditions = hour(wind, wind + spread)
        scores = [
            score(conditions, size, skill, rate(conditions, size, skill))
            for skill in (BEG, INT, ADV)
        ]
        assert scores == sorted(scores), (wind, spread, size)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (80, Band.GREAT),
        (79, Band.GOOD),
        (60, Band.GOOD),
        (59, Band.FAIR),
        (39, Band.POOR),
    ],
)
def test_bands(value: int, expected: Band) -> None:
    """Scores read as great, good, fair or poor."""
    assert band(value) is expected


def slots(*scores: int, start: int = 7, available: bool = True) -> list[Slot]:
    """Return a day's slots from `start` o'clock, one per score."""
    return [
        Slot(DAY + timedelta(hours=start + i), value, available)
        for i, value in enumerate(scores)
    ]


def test_windows_are_two_hours_or_more_at_60() -> None:
    """A window needs two good hours in a row; caution hours break it."""
    windows = find_windows(slots(50, 65, 70, 80, 55, 61, 62, 90), None, None)
    assert [(w.start.hour, w.end.hour, w.hours, w.score) for w in windows] == [
        (8, 11, 3, 72),
        (12, 15, 3, 71),
    ]


def test_single_good_hour_is_not_a_window() -> None:
    """One good hour alone isn't a window."""
    assert find_windows(slots(40, 85, 40), None, None) == []


def test_windows_stay_in_the_sailors_time() -> None:
    """Hours the sailor can't sail break a window."""
    day = [
        *slots(80, 80),
        *slots(80, start=9, available=False),
        *slots(80, 80, start=10),
    ]
    windows = find_windows(day, None, None)
    assert [(w.start.hour, w.end.hour) for w in windows] == [(7, 9), (10, 12)]


def test_windows_need_hours_in_a_row() -> None:
    """A gap between hours ends a window."""
    day = [*slots(80, 80), *slots(80, 80, start=12)]
    assert len(find_windows(day, None, None)) == 2


def test_windows_end_at_sunset() -> None:
    """Windows start no earlier than sunrise and end by sunset."""
    sunrise = DAY + timedelta(hours=6, minutes=20)
    sunset = DAY + timedelta(hours=16, minutes=34)
    windows = find_windows(slots(*[80] * 11, start=6), sunrise, sunset)
    assert [(w.start, w.end) for w in windows] == [(sunrise, sunset)]


def test_windows_cut_short_by_the_sun_still_last_two_hours() -> None:
    """Two hours cut short at sunrise or sunset aren't a window any more."""
    sunrise = DAY + timedelta(hours=7, minutes=29)
    sunset = DAY + timedelta(hours=9, minutes=31)
    # 7:29 to 9:00, and 8:00 to 9:31, are each an hour and a half.
    assert find_windows(slots(80, 80, start=7), sunrise, sunset) == []
    assert find_windows(slots(80, 80, start=8), sunrise, sunset) == []
    # Three hours cut short still make two.
    windows = find_windows(slots(80, 80, 80, start=7), sunrise, sunset)
    assert [(w.start, w.end, w.hours) for w in windows] == [(sunrise, sunset, 3)]


def test_best_window() -> None:
    """The best window has the highest average, or is longer if they're close."""
    short = Window(DAY, DAY + timedelta(hours=2), 80.2, 2)
    long = Window(DAY, DAY + timedelta(hours=4), 79.9, 4)
    worse = Window(DAY, DAY + timedelta(hours=5), 70.0, 5)
    assert best_window([short, long, worse]) is long
    assert best_window([worse, short]) is short
    assert best_window([]) is None


def test_day_score() -> None:
    """A day scores its best window, or at most 59 without one."""
    day = slots(50, 82, 84, 60, 61)
    assert day_score(day, find_windows(day, None, None)) == 72
    no_window = slots(90, 40, 90, 50, 40)
    assert day_score(no_window, find_windows(no_window, None, None)) == 59
    assert day_score(slots(30, 45, 50), []) == 48
    assert day_score(slots(80, 80, available=False), []) is None


def test_confidence() -> None:
    """Confidence follows the typical spread between the models."""

    def hours(*spreads: float) -> list[Hour]:
        return [hour(10, wind_models=(10, 10 + spread, None)) for spread in spreads]

    assert confidence(hours(1, 2, 3, 10)) == (Confidence.HIGH, 3)
    assert confidence(hours(4, 5, 7)) == (Confidence.MEDIUM, 5)
    assert confidence(hours(7, 8)) == (Confidence.LOW, 8)
    assert confidence([hour(10, wind_models=(10, None, None))]) is None


def test_ensemble_spread_lowers_confidence() -> None:
    """A wide ensemble spread lowers confidence, but a narrow one never raises it."""

    def hours(spread: float, sigma: float) -> list[Hour]:
        return [hour(10, wind_models=(10, 10 + spread, None), wind_spread=sigma)] * 3

    assert confidence(hours(1, 1.0)) == (Confidence.HIGH, 1)
    assert confidence(hours(1, 2.5)) == (Confidence.MEDIUM, 1)
    assert confidence(hours(1, 4.0)) == (Confidence.LOW, 1)
    assert confidence(hours(7, 0.5)) == (Confidence.LOW, 7)


def test_is_available() -> None:
    """Sailors sail between the day's start and end, and not on days off."""
    saturday_9 = DAY + timedelta(hours=9)
    assert is_available((Hours(),), saturday_9)
    assert not is_available(None, saturday_9)
    assert is_available((Hours("09:00:00"),), saturday_9)
    assert not is_available((Hours("09:30:00"),), saturday_9)
    assert is_available((Hours(end="10:00:00"),), saturday_9)
    assert not is_available((Hours(end="09:59:00"),), saturday_9)


def test_available_in_several_stretches() -> None:
    """An hour counts in any of the day's stretches, but not in the gap between."""
    day = (Hours("09:00:00", "11:00:00"), Hours("15:00:00", "19:00:00"))
    free = [
        hour for hour in range(24) if is_available(day, DAY + timedelta(hours=hour))
    ]
    assert free == [9, 10, 15, 16, 17, 18]
    # Stretches that meet are one, even off the hour.
    meeting = (Hours("09:30:00", "10:30:00"), Hours("10:30:00", "12:00:00"))
    free = [
        hour for hour in range(24) if is_available(meeting, DAY + timedelta(hours=hour))
    ]
    assert free == [10, 11]
    # Sunrise to 7 AM, and 5 PM to sunset: no limit before and after.
    edges = (Hours(end="07:00:00"), Hours("17:00:00"))
    free = [
        hour for hour in range(24) if is_available(edges, DAY + timedelta(hours=hour))
    ]
    assert free == [0, 1, 2, 3, 4, 5, 6, 17, 18, 19, 20, 21, 22, 23]


def test_available_where_the_clock_is_off_the_hour() -> None:
    """In Adelaide, hours start at half past, and their middle has to fit."""
    adelaide = ZoneInfo("Australia/Adelaide")
    hours = [
        datetime(2026, 11, 13, 14, tzinfo=UTC) + timedelta(hours=n) for n in range(24)
    ]
    starts = [hour.astimezone(adelaide) for hour in hours]
    assert starts[0].hour == 0
    assert starts[0].minute == 30

    def free(day: tuple[Hours, ...]) -> list[str]:
        return [f"{h:%H:%M}" for h in starts if is_available(day, h)]

    assert free((Hours("10:00:00", "12:00:00"),)) == ["09:30", "10:30"]
    assert free((Hours("10:00:00", "11:00:00"),)) == ["09:30"]
    # Stretches on the half hour fit the hours exactly.
    assert free((Hours("09:30:00", "11:30:00"),)) == ["09:30", "10:30"]


def test_steady_level() -> None:
    """A day's best rating has to hold for two hours in a row."""
    good, caution, not_recommended = Level.GOOD, Level.CAUTION, Level.NOT_RECOMMENDED
    assert steady_level([caution, good, caution]) is caution
    assert steady_level([caution, good, good, not_recommended]) is good
    assert steady_level([not_recommended]) is not_recommended


def test_comfort_narrows_the_ideal_wind() -> None:
    """A sailor's own range can narrow the boat's, never widen it."""
    assert ideal_wind(K, INT, Comfort(ideal_low=9, ideal_high=12)) == (9, 12)
    assert ideal_wind(K, BEG, Comfort(ideal_low=4, ideal_high=20)) == (7, 10)
    # A range starting above a beginner's 10 kt limit still sets the light-air
    # end, which every level shares, so every hour within the limit is light.
    assert ideal_wind(K, BEG, Comfort(ideal_low=12)) == (12, 10)
    assert ideal_wind(K, INT, Comfort(ideal_low=12)) == (12, 16)
    # A range that doesn't overlap the boat's is ignored.
    assert ideal_wind(K, INT, Comfort(ideal_low=20, ideal_high=25)) == (7, 16)


def test_comfort_never_lets_a_higher_level_score_lower() -> None:
    """With any comfort settings, a higher level never scores or rates worse."""
    # Seeded, so it fails the same way every time; not for security.
    random = Random(7)  # noqa: S311
    for _ in range(3000):
        low = random.choice([None, random.uniform(0, 20)])
        comfort = Comfort(
            ideal_low=low,
            ideal_high=random.choice([None, random.uniform(low or 0, 40)]),
            coldest=random.choice([None, random.uniform(-20, 35)]),
            rain=random.choice(list(RainTolerance)),
        )
        wind = random.uniform(0, 30)
        conditions = hour(
            wind,
            wind + random.uniform(0, 14),
            wave_height=random.uniform(0, 1.5),
            rain_chance=random.uniform(0, 100),
            temperature=random.uniform(-5, 30),
        )
        for size in SizeClass:
            ratings = [rate(conditions, size, skill) for skill in (BEG, INT, ADV)]
            levels = [rating.level for rating in ratings]
            scores = [
                score(conditions, size, skill, rating, comfort)
                for skill, rating in zip((BEG, INT, ADV), ratings, strict=True)
            ]
            assert levels == sorted(levels, reverse=True), (conditions, size)
            assert scores == sorted(scores), (conditions, size, comfort)
    # The case that found it: a beginner's range ignored, an intermediate's not.
    light = hour(8)
    assert [
        score(light, D, skill, GOOD, Comfort(ideal_low=12)) for skill in (BEG, INT)
    ] == [36, 36]


def test_comfort_changes_scores() -> None:
    """Comfort moves scores, but the rating's cap still holds."""
    # 13 kt is ideal in a keelboat at 16 kt, but past this sailor's 12 kt: one
    # knot of the four up to their limit costs 15.
    assert score(hour(13), K, INT, GOOD) == 100
    assert score(hour(13), K, INT, GOOD, Comfort(ideal_high=12)) == 85
    # A 40% chance of rain costs 20, 14 or 6, by tolerance.
    wet = hour(10, rain_chance=40)
    assert [
        score(wet, K, INT, GOOD, Comfort(rain=tolerance))
        for tolerance in (RainTolerance.AVOID, RainTolerance.SOME, RainTolerance.ANY)
    ] == [80, 86, 94]
    # 8 °C costs 1.2 points per °F below 10 °C, or below the sailor's own.
    cold = hour(10, temperature=8.0)
    assert score(cold, K, INT, GOOD) == 96
    assert score(cold, K, INT, GOOD, Comfort(coldest=5)) == 100
    assert score(cold, K, INT, GOOD, Comfort(coldest=15)) == 85
    caution = Rating(Level.CAUTION)
    assert score(hour(10), K, INT, caution, Comfort(rain=RainTolerance.ANY)) == 55
