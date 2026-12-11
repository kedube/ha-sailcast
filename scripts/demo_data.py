"""Write the panel demo's data from the recorded San Diego week.

The demo page (`npm run demo` in frontend/) answers the panel's commands with
these replies, so the panel can be checked without Home Assistant. They come
from the integration's own code, run on the recorded responses the tests use.

Run it with the development environment:

    .venv/bin/python scripts/demo_data.py
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
import json
import math
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from custom_components.sailcast import alerts as alert_sources, tides as tide_sources  # noqa: E402
from custom_components.sailcast.accuracy import Accuracy, Score  # noqa: E402
from custom_components.sailcast.limits import BOAT_LIMITS, SKILL_WIND_LIMITS  # noqa: E402
from custom_components.sailcast.nowcast import AIRPORT, BUOY, Observation  # noqa: E402
from custom_components.sailcast.outlook import SpotConditions, compute  # noqa: E402
from custom_components.sailcast.planner import sail_status  # noqa: E402
from custom_components.sailcast.profiles import (  # noqa: E402
    ALL_DAY,
    AutoCalendar,
    Boat,
    Hours,
    Profiles,
    Sailor,
    SizeClass,
    Skill,
    Spot,
    WaterType,
)
from custom_components.sailcast.providers import (  # noqa: E402
    ProviderError,
    metar,
    ndbc,
    noaa_coops,
    nws,
    open_meteo,
    openfreemap,
)
from custom_components.sailcast.shoreline import Shoreline, measure  # noqa: E402
from custom_components.sailcast.storage import PlannedSail  # noqa: E402
from custom_components.sailcast.timeline import build, daylight, localize  # noqa: E402
from custom_components.sailcast.week import measured, readings_now, week  # noqa: E402
from custom_components.sailcast.wind import WindGrid, areas  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
OUTPUT = ROOT / "frontend" / "demo" / "data.json"
# When the fixtures were recorded: 2:36 PM in San Diego.
NOW = datetime(2026, 11, 2, 22, 36, tzinfo=UTC)
ZONE = ZoneInfo("America/Los_Angeles")

# Made-up spots in San Diego, as in the tests. The harbor's zone is the one
# with the recorded Small Craft Advisory, so the demo shows a warning.
SPOTS = (
    Spot(
        id="harbor",
        name="Harbor",
        latitude=32.75,
        longitude=-117.27,
        radius=12_000,
        water_type=WaterType.OPEN_COAST,
        offshore=("ne", "e", "se"),
        exposed=("sw", "w", "nw"),
        tide_station="9410170",
        marine_zone="PZZ745",
        buoy="46258",
        airport="KSAN",
        source_names={
            "tide_station": "SAN DIEGO",
            "marine_zone": "Waters from San Mateo Point to Mexico, 10 to 60 nm out",
            "buoy": "Mission Bay West, CA (220)",
            "airport": "San Diego Intl Arpt",
        },
        source_points={"buoy": (32.749, -117.502), "airport": (32.7364, -117.1973)},
    ),
    Spot(
        id="bay",
        name="Bay",
        latitude=32.68,
        longitude=-117.17,
        radius=10_000,
        water_type=WaterType.BAY,
        offshore=("ne", "e"),
        exposed=("s", "sw"),
        tide_station="9410166",
        current_station="PCT0056_1",
        marine_zone="PZZ740",
        buoy="SDBC1",
        airport="KNZY",
        source_names={
            "tide_station": "U.S. Quarantine Station, S.D. Bay",
            "current_station": "North Island",
            "marine_zone": "Coastal waters from San Mateo Point to the Mexican Border",
            "buoy": "9410170 - San Diego, CA",
            "airport": "San Diego/North Island NAS",
        },
        source_points={"buoy": (32.714, -117.174), "airport": (32.6922, -117.2098)},
    ),
    Spot(
        id="river",
        name="River",
        latitude=32.76,
        longitude=-117.24,
        radius=8_000,
        water_type=WaterType.RIVER,
        exposed=("w",),
        tide_station="9410196",
        marine_zone="PZZ740",
        airport="KSAN",
        source_names={
            "tide_station": "Mission Bay",
            "marine_zone": "Coastal waters from San Mateo Point to the Mexican Border",
            "airport": "San Diego Intl Arpt",
        },
        source_points={"airport": (32.7364, -117.1973)},
    ),
)
# The buoys and airports, in the order their forecasts were recorded.
STATIONS = ("46258", "SDBC1", "KSAN", "KNZY")
BOATS = (
    Boat(
        id="keelboat",
        name="Day sailer",
        size_class=SizeClass.SMALL_KEELBOAT,
        length=6.096,
    ),
    # With navigation lights, so the demo shows a boat that sails after dark.
    Boat(
        id="cruiser",
        name="Cruiser",
        size_class=SizeClass.CRUISER,
        length=10.363,
        lights=True,
    ),
)
SAILORS = (
    Sailor(
        id="alex",
        name="Alex",
        skill=Skill.INTERMEDIATE,
        boats=("keelboat", "cruiser"),
        # Sundays have a break in the middle of the day.
        week={
            "wed": (Hours("13:00:00"),),
            "sat": (Hours("09:00:00"),),
            "sun": (Hours("09:00:00", "11:00:00"), Hours("13:00:00", "15:00:00")),
        },
        auto_calendar=AutoCalendar(
            calendar="calendar.family",
            days=("sat", "sun"),
            min_score=60,
            ahead=6,
            spots=("harbor", "bay", "river"),
        ),
    ),
    Sailor(
        id="sam",
        name="Sam",
        skill=Skill.BEGINNER,
        boats=("keelboat",),
        week=dict.fromkeys(("mon", "tue", "wed", "thu", "fri", "sat", "sun"), ALL_DAY),
    ),
)
# Alex took Friday off, so is free all day.
HOURS = {"alex": {date(2026, 11, 6): ALL_DAY}}
CALENDARS = [
    {
        "entity_id": "calendar.family",
        "name": "Family",
        "via": "Local calendar",
        "update": True,
        "delete": True,
    },
    {
        "entity_id": "calendar.club",
        "name": "Sailing club",
        "via": "CalDAV",
        "update": False,
        "delete": False,
    },
]


def fixture(name: str) -> Any:
    """Return a recorded response."""
    return json.loads((FIXTURES / f"{name}.json").read_text())


def shoreline(spot: Spot) -> Shoreline:
    """Measure a spot's shoreline from the recorded map tiles."""
    tiles = []
    for z, x, y in sorted(
        openfreemap.tiles_around(spot.latitude, spot.longitude, openfreemap.REACH_KM)
    ):
        body = (FIXTURES / "tiles" / str(z) / str(x) / f"{y}.pbf").read_bytes()
        tiles.append(openfreemap.water(body, z, x, y))
    on_water, rays = measure(spot.latitude, spot.longitude, tiles)
    return Shoreline(on_water, rays, NOW.replace(minute=1))


def observations() -> dict[str, Observation]:
    """Return the recorded readings at each buoy and airport, by station."""
    nearby = open_meteo.parse_forecast(
        fixture("open_meteo_nearby"), len(STATIONS), open_meteo.NEARBY_VARIABLES
    )
    there = dict(zip(STATIONS, nearby, strict=True))
    marine = open_meteo.parse_marine(
        fixture("open_meteo_marine_buoys"), 2, open_meteo.BUOY_VARIABLES
    )
    reports = metar.parse_reports(fixture("aviationweather_metar"))
    found = {}
    for index, buoy in enumerate(STATIONS[:2]):
        readings = ndbc.parse_readings((FIXTURES / f"ndbc_{buoy}.txt").read_text())
        found[buoy] = Observation(BUOY, buoy, readings, there[buoy], marine[index])
    for airport in STATIONS[2:]:
        found[airport] = Observation(AIRPORT, airport, reports[airport], there[airport])
    return found


def conditions() -> dict[str, SpotConditions]:
    """Build each spot's week from the recorded responses."""
    forecasts = open_meteo.parse_forecast(fixture("open_meteo_forecast"), 3)
    marine = open_meteo.parse_marine(fixture("open_meteo_marine"), 2)
    spreads = [
        open_meteo.Spread(
            tuple(open_meteo.from_unix(t) for t in place["hourly"]["time"]),
            tuple(place["hourly"][open_meteo.SPREAD_VARIABLE]),
        )
        for place in fixture("open_meteo_spread")
    ]
    stations = observations()
    currents = noaa_coops.parse_currents(
        fixture("noaa_currents_PCT0056_1"), "PCT0056_1"
    )
    alerts = nws.parse_alerts(fixture("nws_alerts"), {"PZZ740", "PZZ745"})
    written = {"PZZ740": nws.parse_zone_forecast(fixture("nws_zone_forecast_PZZ740"))}
    today = NOW.astimezone(ZONE).date()
    result = {}
    for index, spot in enumerate(SPOTS):
        station = spot.tide_station or ""
        try:
            hourly = noaa_coops.parse_tide_heights(
                fixture(f"noaa_tides_{station}_h"), station
            )
        except ProviderError:
            # Subordinate stations only have highs and lows.
            hourly = ()
        tides = noaa_coops.Tides(
            station=station,
            events=noaa_coops.parse_tide_events(
                fixture(f"noaa_tides_{station}_hilo"), station
            ),
            hourly=hourly,
        )
        days = [
            daylight(spot.latitude, spot.longitude, today + timedelta(days=n), ZONE)
            for n in range(7)
        ]
        spot_alerts = tuple(alert for alert in alerts if alert.zone == spot.marine_zone)
        spot_currents = currents if spot.current_station else None
        spot_marine = marine[index] if spot.open_water else None
        hours = build(
            forecast=forecasts[index],
            days=days,
            marine=spot_marine,
            tides=tides,
            currents=spot_currents,
            alerts=spot_alerts,
            spread=spreads[index],
        )
        shore = shoreline(spot)
        measured = shore if shore.on_water else None
        spot_observations = tuple(
            stations[station] for station in (spot.buoy, spot.airport) if station
        )
        hours, adjustments = localize(
            hours,
            now=NOW,
            forecast=forecasts[index],
            marine=spot_marine,
            observations=spot_observations,
            open_water=spot.open_water,
            exposed=spot.exposed or (measured.exposed if measured else None),
            fetch=measured.fetch if measured else None,
        )
        result[spot.id] = SpotConditions(
            spot=spot,
            hours=tuple(hours),
            days=tuple(days),
            tides=tides,
            tide_events=tides.events,
            current_events=spot_currents.events if spot_currents else (),
            alerts=spot_alerts,
            observations=spot_observations,
            adjustments=adjustments,
            shoreline=shore,
            marine_text=written.get(spot.marine_zone or ""),
        )
    return result


def made_up_accuracy(spot: SpotConditions) -> dict[str, Any] | None:
    """Return a scorecard for the demo, against the spot's first source of wind.

    The models' past runs weren't recorded, so the numbers are made up.
    """
    source = next(
        (item for item in spot.observations if item.readings.get("wind")), None
    )
    if source is None:
        return None
    return Accuracy(
        kind=source.kind,
        station=source.station,
        start=NOW.replace(minute=0) - timedelta(days=14),
        end=NOW.replace(minute=0),
        hours=318,
        made=NOW.replace(hour=4, minute=0),
        median=Score(error=2.1, bias=0.6),
        models={
            "ecmwf_ifs": Score(error=2.3, bias=0.9),
            "ncep_gfs_seamless": Score(error=2.9, bias=1.8),
            "dwd_icon_seamless": Score(error=2.6, bias=-0.7),
            "gem_seamless": Score(error=2.4, bias=0.2),
        },
    ).as_dict()


def wind_grid(spots: dict[str, SpotConditions]) -> dict[str, Any]:
    """Return the wind map's grid over the three spots, for the demo.

    No grid was recorded, so each point blends the spots' recorded wind,
    weighted by how near each spot is, and the open water to the west gets
    a little more.
    """
    area = areas(SPOTS)[SPOTS[0].id]
    points = area.points
    hours = spots[SPOTS[0].id].hours
    speed, direction, gust = [], [], []
    for latitude, longitude in points:
        weights = [
            1
            / max(
                0.5, (latitude - spot.latitude) ** 2 + (longitude - spot.longitude) ** 2
            )
            for spot in SPOTS
        ]
        total = sum(weights)
        west = (area.east - longitude) / (area.east - area.west)
        point_speed, point_direction, point_gust = [], [], []
        for index in range(len(hours)):
            east = north = gusts = 0.0
            for spot, weight in zip(SPOTS, weights, strict=True):
                hour = spots[spot.id].hours[index]
                angle = math.radians(hour.wind_direction)
                east -= weight * hour.wind * math.sin(angle)
                north -= weight * hour.wind * math.cos(angle)
                gusts += weight * hour.gust
            boost = 1 + 0.25 * west
            east, north = east / total * boost, north / total * boost
            point_speed.append(math.hypot(east, north))
            point_direction.append(math.degrees(math.atan2(-east, -north)) % 360)
            point_gust.append(gusts / total * boost)
        speed.append(tuple(point_speed))
        direction.append(tuple(point_direction))
        gust.append(tuple(point_gust))
    wind = open_meteo.WindPoints(
        times=tuple(hour.start for hour in hours),
        speed=tuple(speed),
        direction=tuple(direction),
        gust=tuple(gust),
    )
    return WindGrid.from_points(area, NOW.replace(minute=5), wind).as_dict(
        NOW, stale=False
    )


def main() -> None:
    """Write the replies the demo answers with."""
    profiles = Profiles(
        spots={spot.id: spot for spot in SPOTS},
        boats={boat.id: boat for boat in BOATS},
        sailors={sailor.id: sailor for sailor in SAILORS},
    )
    spots = conditions()
    results = compute(profiles, spots, HOURS)
    # Saturday's river window, in Alex's own calendar.
    sail = PlannedSail(
        id="demo1",
        sailor="alex",
        boat="keelboat",
        spot="river",
        calendar="calendar.family",
        start=datetime(2026, 11, 7, 21, tzinfo=UTC),
        end=datetime(2026, 11, 8, tzinfo=UTC),
        title="Sailing: River",
        auto=True,
        uid="demo-event",
        score=79,
    )
    planned = [
        sail.as_dict()
        | {"status": sail_status(sail, results, NOW).as_dict(), "can_delete": True}
    ]
    forecasts = {}
    for (sailor_id, spot_id), outlook in results.outlooks.items():
        spot = profiles.spots[spot_id]
        for boat in outlook.boats:
            forecasts[f"{spot_id}|{sailor_id}|{boat.boat.id}"] = week(
                outlook, boat, spots[spot_id], NOW
            ) | {
                "fetched": NOW.replace(minute=5).isoformat(),
                "sources": {
                    key: {"id": value, "name": spot.source_names.get(key)}
                    if (value := getattr(spot, key))
                    else None
                    for key in (
                        "tide_station",
                        "current_station",
                        "marine_zone",
                        "buoy",
                        "airport",
                    )
                }
                | {"sensors": {}},
                "tide": {
                    "provider": tide_sources.provider(spot.tide_station),
                    "datum": found.datum,
                    "station": found.name,
                    "notice": found.notice,
                }
                if spot.tide_station and (found := spots[spot_id].tides)
                else None,
                "warnings": {
                    "provider": alert_sources.provider(spot.marine_zone),
                    "at_pin": spot.marine_zone in alert_sources.AT_PIN,
                    "services": [],
                }
                if spot.marine_zone
                else None,
                "readings": readings_now(spots[spot_id].observations, NOW),
                "measured": measured(spots[spot_id].observations, NOW),
                "accuracy": made_up_accuracy(spots[spot_id]),
                "adjustments": [item.as_dict() for item in spots[spot_id].adjustments],
                "shoreline": {
                    "on_water": shore.on_water,
                    "measured": shore.measured.isoformat(),
                }
                if (shore := spots[spot_id].shoreline)
                else None,
                "planned": [item for item in planned if item["sailor"] == sailor_id],
            }
    config = profiles.as_dict() | {
        "limits": {
            size.value: {
                "wind": limits.wind,
                "gust": limits.gust,
                "wave": limits.wave,
                "ideal_wind": limits.ideal_wind,
            }
            for size, limits in BOAT_LIMITS.items()
        },
        "skills": {skill.value: limit for skill, limit in SKILL_WIND_LIMITS.items()},
        "calendars": CALENDARS,
        "users": [
            {"id": "user-alex", "name": "Alex"},
            {"id": "user-sam", "name": "Sam"},
        ],
    }
    data = {
        "now": NOW.isoformat(),
        "time_zone": str(ZONE),
        "config": config,
        "forecasts": forecasts,
        "planned": {"planned": planned, "skipped": {"alex": [], "sam": []}},
        "wind_grid": wind_grid(spots),
        "shorelines": [
            {
                "latitude": item.spot.latitude,
                "longitude": item.spot.longitude,
                **item.shoreline.as_dict(),
                "exposed": list(item.shoreline.exposed),
            }
            for item in spots.values()
            if item.shoreline
        ],
    }
    OUTPUT.write_text(json.dumps(data, default=_json, separators=(",", ":")))
    print(f"Wrote {OUTPUT.relative_to(ROOT)} ({OUTPUT.stat().st_size // 1024} KB)")


def _json(value: Any) -> Any:
    """Turn dataclasses and enums into JSON."""
    if hasattr(value, "__dataclass_fields__"):
        return asdict(value)
    return str(value)


if __name__ == "__main__":
    main()
