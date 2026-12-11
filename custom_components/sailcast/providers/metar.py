"""Airport weather reports (METAR) from aviationweather.gov.

Airports are found in a box around a spot, split in two where it crosses
the antimeridian. One request gets every airport's latest report, with wind
in knots and visibility in statute miles, which can be written as "10+" for
ten miles or more. aviationweather.gov answers a search that finds nothing
with no content, which is no airports or reports, not a failure.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from fractions import Fraction
import math
from typing import Any, Final

import aiohttp

from . import (
    HISTORY,
    HISTORY_FIELDS,
    ProviderError,
    Reading,
    Readings,
    fetch_json,
    from_unix,
)

STATIONINFO_URL: Final = "https://aviationweather.gov/api/data/stationinfo"
METAR_URL: Final = "https://aviationweather.gov/api/data/metar"
METERS_PER_STATUTE_MILE: Final = 1609.344


@dataclass(frozen=True, slots=True)
class Airport:
    """An airport that sends weather reports."""

    id: str
    name: str
    latitude: float
    longitude: float


async def async_airports_near(
    session: aiohttp.ClientSession, latitude: float, longitude: float, km: float
) -> list[Airport]:
    """Return the airports with weather reports within a box around a point."""
    airports: dict[str, Airport] = {}
    for box in boxes(latitude, longitude, km):
        payload = await fetch_json(
            session, STATIONINFO_URL, {"bbox": box, "format": "json"}
        )
        for airport in parse_airports(payload):
            airports.setdefault(airport.id, airport)
    return list(airports.values())


def boxes(latitude: float, longitude: float, km: float) -> list[str]:
    """Return the box reaching a distance around a point, for aviationweather.gov.

    Each is "south,west,north,east". A box across the antimeridian is split
    into one each side of it.
    """
    lat_span = km / 111.195
    lon_span = km / (111.195 * max(0.01, math.cos(math.radians(latitude))))
    south, north = max(-90.0, latitude - lat_span), min(90.0, latitude + lat_span)
    longitude = (longitude + 180) % 360 - 180
    west, east = longitude - lon_span, longitude + lon_span
    if lon_span >= 180:
        spans = [(-180.0, 180.0)]
    elif west < -180:
        spans = [(west + 360, 180.0), (-180.0, east)]
    elif east > 180:
        spans = [(west, 180.0), (-180.0, east - 360)]
    else:
        spans = [(west, east)]
    return [f"{south:.4f},{w:.4f},{north:.4f},{e:.4f}" for w, e in spans]


async def async_get_reports(
    session: aiohttp.ClientSession, stations: Collection[str]
) -> dict[str, Readings]:
    """Return each airport's latest report, by airport, with the hours before."""
    payload = await fetch_json(
        session,
        METAR_URL,
        {
            "ids": ",".join(sorted(stations)),
            "format": "json",
            "hours": str(int(HISTORY.total_seconds() // 3600)),
        },
    )
    return parse_reports(payload)


def parse_airports(payload: Any) -> list[Airport]:
    """Read stations in a box, keeping the airports that send reports.

    An empty answer is no stations.
    """
    if payload is None:
        return []
    if not isinstance(payload, list):
        raise ProviderError("aviationweather.gov sent no list of stations")
    airports = []
    for station in payload:
        if not isinstance(station, dict) or not isinstance(
            types := station.get("siteType"), list
        ):
            continue
        if "METAR" not in types:
            continue
        try:
            airports.append(
                Airport(
                    id=str(station["icaoId"]),
                    name=str(station.get("site") or station["icaoId"]).strip(),
                    latitude=float(station["lat"]),
                    longitude=float(station["lon"]),
                )
            )
        except KeyError, TypeError, ValueError:
            continue
    return airports


async def async_get_wind_history(
    session: aiohttp.ClientSession, station: str, hours: int
) -> tuple[Reading, ...]:
    """Return an airport's reported wind over the past hours, oldest first."""
    payload = await fetch_json(
        session,
        METAR_URL,
        {"ids": station, "format": "json", "hours": str(hours)},
    )
    readings = parse_reports(payload).get(station)
    return readings.history.get("wind", ()) if readings else ()


def parse_reports(payload: Any) -> dict[str, Readings]:
    """Read reports, keeping each airport's newest, and its wind before that.

    An empty answer, for airports with no recent report, is no reports.
    """
    if payload is None:
        return {}
    if not isinstance(payload, list):
        raise ProviderError("aviationweather.gov sent no list of reports")
    by_station: dict[str, list[dict[str, Any]]] = {}
    for report in payload:
        if not isinstance(report, dict) or not isinstance(report.get("obsTime"), int):
            continue
        station = report.get("icaoId")
        if not isinstance(station, str) or not station:
            continue
        by_station.setdefault(station, []).append(report)
    readings = {}
    for station, reports in by_station.items():
        found = []
        for report in sorted(reports, key=lambda item: item["obsTime"]):
            try:
                found.append(_readings(report))
            except ValueError:
                continue
        if not found:
            continue
        history = {
            key: tuple(item.fields[key] for item in found if key in item.fields)
            for key in HISTORY_FIELDS
        }
        readings[station] = Readings(
            found[-1].fields, {key: items for key, items in history.items() if items}
        )
    return readings


def _readings(report: dict[str, Any]) -> Readings:
    time = from_unix(report["obsTime"])
    fields: dict[str, Reading] = {}
    wind = _number(report.get("wspd"))
    if wind is not None:
        fields["wind"] = Reading(wind, time)
        # Reports leave gusts out unless they're well over the mean wind, so
        # a missing gust says nothing about how gusty it is.
        if (gust := _number(report.get("wgst"))) is not None:
            fields["gust"] = Reading(max(wind, gust), time)
        # Calm air has no direction, and VRB means it keeps changing.
        direction = _number(report.get("wdir"))
        if direction is not None and wind > 0:
            fields["wind_direction"] = Reading(direction % 360, time)
    if (temperature := _number(report.get("temp"))) is not None:
        fields["temperature"] = Reading(temperature, time)
    if (miles := visibility_miles(report.get("visib"))) is not None:
        fields["visibility"] = Reading(miles * METERS_PER_STATUTE_MILE, time)
    return Readings(fields)


def visibility_miles(value: Any) -> float | None:
    """Return a report's visibility in statute miles.

    It's a number, or text such as "10+" (ten or more), "1/2" or "1 1/2".
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip().rstrip("+").removeprefix("M").removeprefix("P")
    if not text:
        return None
    try:
        return float(sum(Fraction(part) for part in text.split()))
    except ValueError, ZeroDivisionError:
        return None


def _number(value: Any) -> float | None:
    """Return a report's number, or None if it's missing, NaN or infinite."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None
