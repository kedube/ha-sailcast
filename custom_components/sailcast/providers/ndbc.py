"""NDBC: readings from buoys and coastal stations, and where they are.

Each station's realtime file holds 45 days, newest first. NDBC answers range
requests, so SailCast reads only the first 16 KB: at least the last 12
hours, even from stations that report every 6 minutes. "MM" means missing,
as do NaN and infinite values. Fields arrive on their own schedules, so each
field's newest value is kept with its own time, and the wind's, gusts' and
direction's earlier ones too, for the day chart.

Forecasts give the wind 10 m above the water, but a buoy's anemometer is
about 3 to 5 m up, where the wind is some 8 to 12% lighter, and a pier's can
be 20 m up. Each station's page says how high its anemometer is, and its
wind and gusts are scaled to 10 m along the log wind profile over open water.
A station whose page doesn't say is left as it reads.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
import html
import math
import re
from typing import Final
from urllib.parse import quote

import aiohttp

from . import (
    HISTORY,
    HISTORY_FIELDS,
    ProviderError,
    Reading,
    Readings,
    fetch_bytes,
    finite,
)

STATIONS_URL: Final = "https://www.ndbc.noaa.gov/activestations.xml"
REALTIME_URL: Final = "https://www.ndbc.noaa.gov/data/realtime2/{station}.txt"
STATION_PAGE_URL: Final = "https://www.ndbc.noaa.gov/station_page.php?station={station}"
READ_BYTES: Final = 16384
# A whole realtime file, 45 days of readings every 10 minutes, is under 1 MB.
FILE_BYTES: Final = 4 * 1024 * 1024
PAGE_BYTES: Final = 262_144
# The height forecasts give the wind at, and the roughness of open water (m).
STANDARD_HEIGHT: Final = 10.0
ROUGHNESS: Final = 0.0002
# Higher than this, the profile over open water no longer fits (m).
HIGHEST: Final = 30.0
KNOTS_PER_METER_PER_SECOND: Final = 1.943844
METERS_PER_NAUTICAL_MILE: Final = 1852.0
MISSING: Final = "MM"

# The columns SailCast reads, what it calls them, and the factor to SailCast's
# units: knots for wind, meters for visibility. The wave period is the average
# (APD), not the dominant (DPD), to compare with the forecast's mean period.
COLUMNS: Final = {
    "WSPD": ("wind", KNOTS_PER_METER_PER_SECOND),
    "GST": ("gust", KNOTS_PER_METER_PER_SECOND),
    "WDIR": ("wind_direction", 1.0),
    "WVHT": ("wave_height", 1.0),
    "APD": ("wave_period", 1.0),
    "MWD": ("wave_direction", 1.0),
    "ATMP": ("temperature", 1.0),
    "WTMP": ("water_temperature", 1.0),
    "VIS": ("visibility", METERS_PER_NAUTICAL_MILE),
}
_TIME_COLUMNS: Final = ("YY", "MM", "DD", "hh", "mm")


@dataclass(frozen=True, slots=True)
class Buoy:
    """A buoy or coastal station that reports weather or waves."""

    id: str
    name: str
    latitude: float
    longitude: float


async def async_stations(session: aiohttp.ClientSession) -> list[Buoy]:
    """Return every active station that reports weather or waves."""
    body = await fetch_bytes(session, STATIONS_URL)
    return parse_stations(body.decode("utf-8", "replace"))


async def async_get_readings(session: aiohttp.ClientSession, station: str) -> Readings:
    """Return a station's latest reading of each field."""
    body = await fetch_bytes(
        session,
        REALTIME_URL.format(station=quote(station.upper(), safe="")),
        headers={"Range": f"bytes=0-{READ_BYTES - 1}"},
        limit=READ_BYTES,
    )
    return parse_readings(body.decode("ascii", "replace"))


async def async_get_whole_file(session: aiohttp.ClientSession, station: str) -> str:
    """Return a station's whole realtime file, some 45 days.

    It's asked for once a day at most. Its thousands of rows are read with
    parse_wind_history in a worker thread.
    """
    body = await fetch_bytes(
        session,
        REALTIME_URL.format(station=quote(station.upper(), safe="")),
        limit=FILE_BYTES,
    )
    return body.decode("ascii", "replace")


def parse_wind_history(text: str) -> tuple[Reading, ...]:
    """Read every wind reading in a realtime file, oldest first, in knots."""
    lines = text.splitlines()
    header = next((line for line in lines if line.startswith("#YY")), None)
    if header is None:
        raise ProviderError("NDBC's file has no header")
    columns = {name: index for index, name in enumerate(header[1:].split())}
    if "WSPD" not in columns:
        return ()
    found = []
    for line in lines:
        parts = line.split()
        if line.startswith("#") or len(parts) != len(columns):
            continue
        if (time := _time(parts, columns)) is None:
            continue
        if (value := _value(parts[columns["WSPD"]])) is not None:
            found.append(Reading(value * KNOTS_PER_METER_PER_SECOND, time))
    return tuple(reversed(found))


async def async_anemometer_height(
    session: aiohttp.ClientSession, station: str
) -> float | None:
    """Return how high above the water a station reads the wind, if NDBC says."""
    body = await fetch_bytes(
        session,
        STATION_PAGE_URL.format(station=quote(station.upper(), safe="")),
        limit=PAGE_BYTES,
    )
    return parse_anemometer_height(body.decode("utf-8", "replace"))


def parse_anemometer_height(text: str) -> float | None:
    """Read a station page's anemometer height, above the water, in meters.

    The page gives the site's elevation above mean sea level ("sea level" on
    a buoy) and the anemometer's height above the site.
    """
    plain = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)))
    anemometer = re.search(
        r"Anemometer height:\s*([\d.]+)\s*m above site elevation", plain
    )
    site = re.search(
        r"Site elevation:\s*(?:sea level|([\d.]+)\s*m above mean sea level)", plain
    )
    if anemometer is None or site is None:
        return None
    try:
        height = float(anemometer[1]) + (float(site[1]) if site[1] else 0.0)
    except ValueError:
        return None
    return height if 0 < height <= HIGHEST else None


def at_standard_height(readings: Readings, height: float | None) -> Readings:
    """Return readings with wind and gusts scaled from the anemometer to 10 m."""
    if height is None:
        return readings
    factor = math.log(STANDARD_HEIGHT / ROUGHNESS) / math.log(height / ROUGHNESS)
    fields = dict(readings.fields)
    history = dict(readings.history)
    for key in ("wind", "gust"):
        if (reading := fields.get(key)) is not None:
            fields[key] = replace(
                reading, value=reading.value * factor, from_height=height
            )
        if key in history:
            history[key] = tuple(
                replace(item, value=item.value * factor, from_height=height)
                for item in history[key]
            )
    return Readings(fields, history)


def _time(parts: list[str], columns: dict[str, int]) -> datetime | None:
    """Return when a row was read, if its time can be read."""
    try:
        year, month, day, hour, minute = (
            int(parts[columns[name]]) for name in _TIME_COLUMNS
        )
        return datetime(year, month, day, hour, minute, tzinfo=UTC)
    except ValueError:
        return None


def _value(raw: str) -> float | None:
    """Return a column's number, or None if it's missing or not a number."""
    if raw == MISSING:
        return None
    try:
        return finite(raw)
    except ValueError:
        return None


def parse_stations(text: str) -> list[Buoy]:
    """Read NDBC's list of active stations, keeping those with readings.

    The list is flat, one element per station with everything in its
    attributes, so it's read without an XML parser.
    """
    buoys = []
    for element in re.findall(r"<station\s([^>]*?)/?>", text):
        attributes = dict(re.findall(r'(\w+)="([^"]*)"', element))
        if attributes.get("met") != "y" or "id" not in attributes:
            continue
        try:
            latitude = float(attributes["lat"])
            longitude = float(attributes["lon"])
        except KeyError, ValueError:
            continue
        buoys.append(
            Buoy(
                id=attributes["id"].upper(),
                name=html.unescape(attributes.get("name", "")).strip(),
                latitude=latitude,
                longitude=longitude,
            )
        )
    return buoys


def parse_readings(text: str) -> Readings:
    """Read the newest value of each field from the start of a realtime file.

    The wind, gusts and direction keep every reading too, oldest first, back
    to HISTORY before the newest row.
    """
    lines = text.splitlines()
    if lines and not text.endswith("\n"):
        # The range ends partway through a line.
        lines.pop()
    header = next((line for line in lines if line.startswith("#YY")), None)
    if header is None:
        raise ProviderError("NDBC's file has no header")
    columns = {name: index for index, name in enumerate(header[1:].split())}
    if any(name not in columns for name in _TIME_COLUMNS):
        raise ProviderError("NDBC's file has no times")
    fields: dict[str, Reading] = {}
    history: dict[str, list[Reading]] = {}
    newest: datetime | None = None
    for line in lines:
        if line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != len(columns) or (time := _time(parts, columns)) is None:
            continue
        newest = newest or time
        for column, (key, factor) in COLUMNS.items():
            kept = key in HISTORY_FIELDS and newest - time <= HISTORY
            if (key in fields and not kept) or column not in columns:
                continue
            if (value := _value(parts[columns[column]])) is None:
                continue
            reading = Reading(value * factor, time)
            fields.setdefault(key, reading)
            if kept:
                history.setdefault(key, []).append(reading)
    return Readings(
        fields, {key: tuple(reversed(items)) for key, items in history.items()}
    )
