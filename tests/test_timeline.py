"""Tests for the hourly conditions timeline."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
import math
import statistics
from zoneinfo import ZoneInfo

import pytest

from custom_components.sailcast.geo import angle_between, relative_wind
from custom_components.sailcast.limits import Level
from custom_components.sailcast.nowcast import Strike
from custom_components.sailcast.profiles import SizeClass, Skill
from custom_components.sailcast.providers import noaa_coops, nws, open_meteo
from custom_components.sailcast.rating import rate
from custom_components.sailcast.timeline import (
    Alert,
    Daylight,
    Hour,
    build,
    daylight,
    localize,
)

from .conftest import BAY_POINT, HARBOR_POINT, fixture

PACIFIC = ZoneInfo("America/Los_Angeles")
FIRST_DAY = date(2026, 11, 2)
HOUR = timedelta(hours=1)


def days(point: tuple[float, float], count: int = 7) -> list[Daylight]:
    """Return a week of sunrises and sunsets at a point."""
    return [
        daylight(*point, FIRST_DAY + timedelta(days=offset), PACIFIC)
        for offset in range(count)
    ]


@pytest.fixture(name="forecasts")
def forecasts_fixture() -> list[open_meteo.Forecast]:
    """Return the recorded forecast for the three spots."""
    return open_meteo.parse_forecast(fixture("open_meteo_forecast"), 3)


@pytest.fixture(name="marine")
def marine_fixture() -> list[open_meteo.Marine]:
    """Return the recorded marine data for the two open water spots."""
    return open_meteo.parse_marine(fixture("open_meteo_marine"), 2)


def tides(station: str, *, hourly: bool) -> noaa_coops.Tides:
    """Return a station's recorded tides."""
    events = noaa_coops.parse_tide_events(
        fixture(f"noaa_tides_{station}_hilo"), station
    )
    if not hourly:
        return noaa_coops.Tides(station, events)
    heights = noaa_coops.parse_tide_heights(fixture(f"noaa_tides_{station}_h"), station)
    return noaa_coops.Tides(station, events, heights)


def test_hours_cover_the_local_days(forecasts: list[open_meteo.Forecast]) -> None:
    """The timeline starts at local midnight and keeps the forecast's hours."""
    hours = build(forecast=forecasts[0], days=days(HARBOR_POINT))
    assert hours[0].start == datetime(2026, 11, 2, 8, tzinfo=UTC)
    assert all(b.start - a.start == HOUR for a, b in pairwise(hours))
    # The recording ends partway through the seventh day.
    assert hours[-1].start == datetime(2026, 11, 8, 23, tzinfo=UTC)


def test_models_are_combined(forecasts: list[open_meteo.Forecast]) -> None:
    """Wind is the middle model; rain chance, CAPE and codes the highest.

    The recording has no GEM, so the wind is the middle of three.
    """
    forecast = forecasts[0]
    hours = build(forecast=forecast, days=days(HARBOR_POINT))
    hour = hours[30]
    index = forecast.times.index(hour.start)
    winds = forecast.at("wind_speed_10m", index)
    assert hour.wind_models == winds
    assert winds[3] is None
    assert hour.wind == statistics.median(winds[:3])
    assert hour.gust == statistics.median(forecast.at("wind_gusts_10m", index))
    assert hour.rain_chance == max(forecast.at("precipitation_probability", index))
    visibilities = [v for v in forecast.at("visibility", index) if v is not None]
    assert hour.visibility == min(visibilities)
    assert 0 <= hour.wind_direction < 360


def test_daylight(forecasts: list[open_meteo.Forecast]) -> None:
    """An hour is daylight when most of it is between sunrise and sunset."""
    week = days(HARBOR_POINT)
    first = week[0]
    assert first.sunrise.astimezone(PACIFIC).hour == 6
    assert first.sunset.astimezone(PACIFIC).hour == 16
    hours = build(forecast=forecasts[0], days=week)
    local = {hour.start.astimezone(PACIFIC).hour: hour.daylight for hour in hours[:24]}
    assert not local[5]
    assert local[6]
    assert local[16]
    assert not local[17]


def test_polar_days() -> None:
    """Where the sun stays up or down all day, daylight covers all or none of it."""
    arctic = (78.2, 15.6)
    oslo = ZoneInfo("Europe/Oslo")
    summer = daylight(*arctic, date(2026, 6, 21), oslo)
    winter = daylight(*arctic, date(2026, 12, 21), oslo)
    assert summer.sunset - summer.sunrise == timedelta(days=1)
    assert winter.sunrise == winter.sunset
    noon = datetime(2026, 12, 21, 12, tzinfo=oslo)
    assert not winter.covers(noon)


def test_night_near_the_polar_day_and_night() -> None:
    """Where twilight lasts all night or the sun barely rises, night isn't day."""
    oslo = ZoneInfo("Europe/Oslo")
    # Trondheim at midsummer: the sun sets at 11:37 PM and rises at 3:03 AM.
    trondheim = daylight(63.43, 10.39, date(2026, 6, 21), oslo)
    assert not trondheim.covers(datetime(2026, 6, 21, 1, tzinfo=oslo))
    assert trondheim.covers(datetime(2026, 6, 21, 12, tzinfo=oslo))
    assert trondheim.sunset.astimezone(oslo).hour == 23
    # Bodø in December: the sun is up for at most an hour or two around noon.
    bodo = daylight(67.28, 14.40, date(2026, 12, 10), oslo)
    assert bodo.sunset - bodo.sunrise <= timedelta(hours=2)
    assert not bodo.covers(datetime(2026, 12, 10, 8, tzinfo=oslo))
    assert not bodo.covers(datetime(2026, 12, 10, 21, tzinfo=oslo))
    # Reykjavik at midsummer: the sun sets just after midnight.
    reykjavik = ZoneInfo("Atlantic/Reykjavik")
    summer = daylight(64.15, -21.94, date(2026, 6, 20), reykjavik)
    assert summer.sunset.astimezone(reykjavik).date() == date(2026, 6, 21)
    assert not summer.covers(datetime(2026, 6, 20, 1, tzinfo=reykjavik))


def test_daylight_far_from_the_time_zone() -> None:
    """A spot far from Home Assistant's time zone gets its own daylight."""
    # Sydney, seen from California: the sun is up from about 10:45 AM to
    # 12:35 AM, and down in the small hours.
    sydney = daylight(-33.86, 151.21, date(2026, 11, 16), PACIFIC)
    assert sydney.covers(datetime(2026, 11, 16, 14, tzinfo=PACIFIC))
    assert not sydney.covers(datetime(2026, 11, 16, 4, tzinfo=PACIFIC))


def test_marine_data(
    forecasts: list[open_meteo.Forecast], marine: list[open_meteo.Marine]
) -> None:
    """Open water spots get waves and water temperature."""
    hours = build(forecast=forecasts[0], days=days(HARBOR_POINT), marine=marine[0])
    hour = hours[10]
    index = marine[0].times.index(hour.start)
    assert hour.wave_height == marine[0].values["wave_height"][index]
    assert hour.wave_period == marine[0].values["wave_period"][index]
    assert hour.water_temperature is not None
    river = build(forecast=forecasts[2], days=days(HARBOR_POINT))
    assert river[10].wave_height is None


def test_hourly_tides(forecasts: list[open_meteo.Forecast]) -> None:
    """A harmonic station's hourly heights are used as they are."""
    station = tides("9410170", hourly=True)
    hours = build(forecast=forecasts[0], days=days(HARBOR_POINT), tides=station)
    heights = dict(station.hourly)
    for hour in hours[:48]:
        assert hour.tide_height == heights[hour.start]
    # Between a low and the next high, the tide is rising.
    low = next(event for event in station.events if not event.high)
    after = next(hour for hour in hours if hour.start > low.time)
    assert after.tide_rising is True


def test_interpolated_tides(forecasts: list[open_meteo.Forecast]) -> None:
    """A subordinate station's highs and lows are joined by a cosine curve."""
    station = tides("9410166", hourly=False)
    hours = build(forecast=forecasts[1], days=days(BAY_POINT), tides=station)
    for hour in hours:
        before = [event for event in station.events if event.time <= hour.start]
        after = [event for event in station.events if event.time > hour.start]
        if not before or not after:
            assert hour.tide_height is None
            continue
        low, high = sorted((before[-1].height, after[0].height))
        assert hour.tide_height is not None
        assert low <= hour.tide_height <= high
        assert hour.tide_rising is after[0].high


def test_currents(forecasts: list[open_meteo.Forecast]) -> None:
    """Currents between slack and peak times follow a cosine curve."""
    currents = noaa_coops.parse_currents(
        fixture("noaa_currents_PCT0056_1"), "PCT0056_1"
    )
    hours = build(forecast=forecasts[1], days=days(BAY_POINT), currents=currents)
    speeds = [hour.current for hour in hours if hour.current is not None]
    assert max(speeds) > 0 > min(speeds)
    peak = max(abs(event.speed) for event in currents.events)
    assert max(abs(speed) for speed in speeds) <= peak
    for hour in hours:
        if hour.current is not None and hour.current > 0:
            assert hour.current_direction == currents.flood_direction
        elif hour.current is not None and hour.current < 0:
            assert hour.current_direction == currents.ebb_direction
    assert {hour.current_source for hour in hours if hour.current is not None} == {
        "noaa"
    }


def with_ocean_currents(
    marine: open_meteo.Marine, speed: float, toward: float
) -> open_meteo.Marine:
    """Return marine data with the same ocean current every hour but the first."""
    count = len(marine.times)
    return replace(
        marine,
        values=dict(marine.values)
        | {
            "ocean_current_velocity": (None, *(speed,) * (count - 1)),
            "ocean_current_direction": (None, *(toward,) * (count - 1)),
        },
    )


def test_model_currents(
    forecasts: list[open_meteo.Forecast], marine: list[open_meteo.Marine]
) -> None:
    """The ocean model's current is its speed and where it flows: no flood or ebb."""
    rough = with_ocean_currents(marine[1], 0.6, 135.0)
    hours = build(
        forecast=forecasts[1], days=days(BAY_POINT), marine=rough, model_currents=True
    )
    known = [hour for hour in hours if hour.current is not None]
    assert known
    assert {(hour.current, hour.current_direction) for hour in known} == {(0.6, 135.0)}
    assert {hour.current_source for hour in known} == {"model"}
    # Only when the spot picked it.
    plain = build(forecast=forecasts[1], days=days(BAY_POINT), marine=rough)
    assert all(hour.current is None for hour in plain)


def test_model_currents_need_both_values(
    forecasts: list[open_meteo.Forecast], marine: list[open_meteo.Marine]
) -> None:
    """An hour the model gives no speed or no direction for has no current."""
    count = len(marine[1].times)
    gaps = replace(
        marine[1],
        values=dict(marine[1].values)
        | {
            "ocean_current_velocity": (0.4,) * count,
            "ocean_current_direction": (None,) * count,
        },
    )
    hours = build(
        forecast=forecasts[1], days=days(BAY_POINT), marine=gaps, model_currents=True
    )
    assert all(hour.current is None for hour in hours)
    # Marine data recorded before SailCast asked for currents has none.
    hours = build(
        forecast=forecasts[1],
        days=days(BAY_POINT),
        marine=marine[1],
        model_currents=True,
    )
    assert all(hour.current is None for hour in hours)


@pytest.mark.parametrize(
    ("toward", "felt"),
    [
        # A northerly blows toward the south.
        (180.0, 8.0),
        (0.0, 12.0),
        (90.0, math.hypot(10, 2)),
    ],
)
def test_relative_wind(toward: float, felt: float) -> None:
    """Current with the wind takes from it, against it adds, and across it turns it."""
    speed, direction = relative_wind(10.0, 0.0, 2.0, toward)
    assert speed == pytest.approx(felt)
    if toward == 90.0:
        # Water flowing east makes a northerly come a little from the east.
        assert direction == pytest.approx(math.degrees(math.atan2(2, 10)))
    else:
        assert angle_between(direction, 0.0) == pytest.approx(0.0, abs=1e-9)


def test_relative_wind_in_a_calm() -> None:
    """Where the current cancels the wind, its direction stays."""
    assert relative_wind(1.5, 200.0, 1.5, 20.0) == (pytest.approx(0.0), 200.0)


def test_wind_on_the_water(forecasts: list[open_meteo.Forecast]) -> None:
    """The current turns the wind over the ground into the wind on the water."""
    hours = build(forecast=forecasts[0], days=days(HARBOR_POINT))[:3]
    start = hours[0].start
    plain = [
        replace(
            hour,
            wind=12.0,
            gust=16.0,
            wind_direction=270.0,
            wind_models=(11.0, 12.0, None, 13.0),
        )
        for hour in hours
    ]
    # A westerly blows east: an ebb flowing west is against it, a flood
    # flowing east is with it, and the last hour has no current.
    against = replace(plain[0], current=-1.5, current_direction=270.0)
    along = replace(plain[1], current=1.5, current_direction=90.0)
    found, _ = localize([against, along, plain[2]], now=start)
    assert found[0].wind == pytest.approx(13.5)
    assert found[0].gust == pytest.approx(17.5)
    assert found[0].wind_direction == pytest.approx(270.0)
    assert found[0].wind_models == pytest.approx((12.5, 13.5, None, 14.5))
    assert (found[0].ground_wind, found[0].ground_gust) == (12.0, 16.0)
    assert found[1].wind == pytest.approx(10.5)
    assert found[1].gust == pytest.approx(14.5)
    assert found[2].wind == 12.0
    assert found[2].ground_wind is None


def test_gusts_stay_above_the_wind_on_the_water() -> None:
    """In a near calm, a current can't drop the gusts below the wind."""
    hour = Hour(
        start=datetime(2026, 11, 2, 20, tzinfo=UTC),
        daylight=True,
        wind=1.0,
        gust=3.0,
        wind_direction=0.0,
        current=2.5,
        current_direction=180.0,
        current_source="noaa",
    )
    (found,), _ = localize([hour], now=hour.start)
    assert found.gust >= found.wind


def test_alerts_apply_from_onset_to_end(
    forecasts: list[open_meteo.Forecast],
) -> None:
    """An alert covers the hours between its onset and end, not before."""
    alerts = nws.parse_alerts(fixture("nws_alerts"), {"PZZ745"})
    hours = build(forecast=forecasts[0], days=days(HARBOR_POINT), alerts=alerts)
    covered = [hour.start for hour in hours if hour.alerts]
    assert covered[0] == datetime(2026, 11, 3, 21, tzinfo=UTC)
    assert covered[-1] == datetime(2026, 11, 4, 11, tzinfo=UTC)
    assert len(covered) == 15


def test_alert_partway_through_an_hour(
    forecasts: list[open_meteo.Forecast],
) -> None:
    """An alert that starts partway through an hour covers that hour."""
    start = datetime(2026, 11, 5, 18, 30, tzinfo=UTC)
    alert = Alert(
        event="Gale Warning", zone="PZZ740", start=start, end=start + timedelta(hours=2)
    )
    hours = build(forecast=forecasts[0], days=days(HARBOR_POINT), alerts=[alert])
    covered = [hour.start.hour for hour in hours if hour.alerts]
    assert covered == [18, 19, 20]


def test_no_days_no_hours(forecasts: list[open_meteo.Forecast]) -> None:
    """Without any days there's nothing to build."""
    assert build(forecast=forecasts[0], days=[]) == []


NOON = datetime(2026, 11, 2, 20, tzinfo=UTC)


def made_up(*hours: dict[str, tuple[float | None, ...]]) -> open_meteo.Forecast:
    """Return a forecast from noon, each hour giving some variables' models.

    A model left off the end, such as GEM, has no value.
    """

    def value(hour: dict[str, tuple[float | None, ...]], variable: str, model: int):
        given = hour.get(variable, ())
        return given[model] if model < len(given) else None

    return open_meteo.Forecast(
        times=tuple(NOON + HOUR * index for index in range(len(hours))),
        values={
            variable: tuple(
                tuple(value(hour, variable, model) for hour in hours)
                for model in range(len(open_meteo.models_for(variable)))
            )
            for variable in open_meteo.FORECAST_VARIABLES
        },
    )


def test_wind_from_four_models() -> None:
    """GEM joins the wind: with four, it's the mean of the middle two.

    Gusts and everything else still come from the three global models.
    """
    forecast = made_up(
        {
            "wind_speed_10m": (10.0, 20.0, 12.0, 14.0),
            "wind_gusts_10m": (15.0, 26.0, 18.0),
            "wind_direction_10m": (200.0, 200.0, 200.0),
        }
    )
    (hour,) = build(forecast=forecast, days=days(HARBOR_POINT))
    assert hour.wind_models == (10.0, 20.0, 12.0, 14.0)
    assert hour.wind == 13.0
    assert hour.gust == 18.0


def test_values_that_arent_numbers_are_left_out() -> None:
    """A NaN or endless value from one model never reaches the hour."""
    nan, inf = math.nan, math.inf
    forecast = made_up(
        {
            # Sorted with a NaN in it, the middle of these used to be 8 kt.
            "wind_speed_10m": (nan, 8.0, 30.0),
            "wind_gusts_10m": (inf, None, 36.0),
            "wind_direction_10m": (nan, 200.0, 220.0),
            "visibility": (nan, 5000.0, None),
            "weather_code": (nan, 3.0, None),
            "cape": (-inf, 100.0, None),
        }
    )
    marine = open_meteo.Marine(
        times=(NOON,),
        values={
            "wave_height": (nan,),
            "wave_period": (inf,),
            "wave_direction": (None,),
            "sea_surface_temperature": (16.0,),
        },
    )
    spread = open_meteo.Spread(times=(NOON,), values=(nan,))
    (hour,) = build(
        forecast=forecast, days=days(HARBOR_POINT), marine=marine, spread=spread
    )
    assert hour.wind == 19.0
    assert hour.wind_models == (None, 8.0, 30.0, None)
    assert hour.gust == 36.0
    assert hour.wind_direction == pytest.approx(210.0)
    assert (hour.visibility, hour.weather_code, hour.cape) == (5000.0, 3, 100.0)
    assert (hour.wave_height, hour.wave_period) == (None, None)
    assert hour.water_temperature == 16.0
    assert hour.wind_spread is None


def test_hours_without_a_wind_direction_are_left_out() -> None:
    """An hour whose wind direction isn't known can't be rated, so it's dropped."""
    forecast = made_up(
        {
            "wind_speed_10m": (12.0, 13.0, 14.0),
            "wind_direction_10m": (90.0, 90.0, 90.0),
        },
        {"wind_speed_10m": (12.0, 13.0, 14.0)},
        {
            "wind_speed_10m": (12.0, 13.0, 14.0),
            "wind_direction_10m": (math.nan, None, math.inf),
        },
        {
            "wind_speed_10m": (math.nan, None, math.inf),
            "wind_direction_10m": (90.0,) * 3,
        },
    )
    hours = build(forecast=forecast, days=days(HARBOR_POINT))
    assert [hour.start for hour in hours] == [NOON]
    assert hours[0].wind_direction == pytest.approx(90.0)


def test_special_marine_warning_holds_for_30_minutes(
    forecasts: list[open_meteo.Forecast],
) -> None:
    """A Special Marine Warning covers the half hour after it ends, as lightning."""
    start = datetime(2026, 11, 5, 18, 10, tzinfo=UTC)
    end = datetime(2026, 11, 5, 19, 45, tzinfo=UTC)
    special = Alert(event="Special Marine Warning", zone="PZZ740", start=start, end=end)
    gale = Alert(event="Gale Warning", zone="PZZ740", start=start, end=end)
    for alert, expected in ((special, [18, 19, 20]), (gale, [18, 19])):
        hours = build(forecast=forecasts[0], days=days(HARBOR_POINT), alerts=[alert])
        assert [hour.start.hour for hour in hours if hour.alerts] == expected


def test_lightning_strike_makes_the_next_hours_dangerous(
    forecasts: list[open_meteo.Forecast],
) -> None:
    """A strike within 10 miles marks the hours until 30 minutes after it."""
    hours = build(forecast=forecasts[0], days=days(HARBOR_POINT))
    now = datetime(2026, 11, 5, 18, 50, tzinfo=UTC)
    strike = Strike(distance=12.0, time=now - timedelta(minutes=5))
    marked, _ = localize(hours, now=now, strike=strike)
    assert [hour.start.hour for hour in marked if hour.lightning] == [18, 19]
    assert {hour.lightning for hour in marked if hour.lightning} == {12.0}
    level = rate(
        next(hour for hour in marked if hour.lightning),
        SizeClass.LARGE_CRUISER,
        Skill.ADVANCED,
    ).level
    assert level is Level.DANGEROUS
    # Further than 10 miles (16.09 km), or long enough ago, it marks nothing.
    far = Strike(distance=16.2, time=now)
    old = Strike(distance=3.0, time=now - timedelta(minutes=31))
    for other in (far, old, None):
        unmarked, _ = localize(hours, now=now, strike=other)
        assert not any(hour.lightning for hour in unmarked)
