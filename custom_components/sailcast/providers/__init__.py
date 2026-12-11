"""Data providers. Each turns one service's responses into plain data.

The rating code never sees a provider's format, so adding a country's tide
or warning service doesn't touch it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
import json
import math
from typing import Any, Final

import aiohttp

# Weather.gov and aviationweather.gov require a User-Agent that names the app.
USER_AGENT: Final = (
    "SailCast for Home Assistant (https://github.com/kedube/ha-sailcast)"
)
TIMEOUT: Final = 30
# The most of an answer that's read: far more than any needs, so a broken
# or endless one can't fill memory.
MAX_BYTES: Final = 16 * 1024 * 1024
# How much of an error's body is read for its message.
ERROR_BYTES: Final = 1024
_CHUNK: Final = 65536
# The fields whose past readings are kept, for the day chart, and how far back.
HISTORY_FIELDS: Final = ("wind", "gust", "wind_direction")
HISTORY: Final = timedelta(hours=12)


class ProviderError(Exception):
    """A provider couldn't get or read its data."""


class NotFoundError(ProviderError):
    """A provider says it has nothing at that address (HTTP 404)."""


@dataclass(frozen=True, slots=True)
class Reading:
    """One measured value and when it was measured.

    `from_height` is set on wind and gusts scaled to the 10 m that forecasts
    are for: the height above the water they were measured at, in meters.
    """

    value: float
    time: datetime
    from_height: float | None = None


@dataclass(frozen=True, slots=True)
class Readings:
    """The latest reading of each field at one buoy, airport or set of sensors.

    Fields arrive on their own schedules, so each keeps its own time. Wind is
    in knots and directions in degrees it comes from; everything else is in
    SI units. `history` holds the past readings of wind, gusts and direction,
    oldest first, going back as far as HISTORY, where a source gives them.
    """

    fields: Mapping[str, Reading] = field(default_factory=dict)
    history: Mapping[str, tuple[Reading, ...]] = field(default_factory=dict)

    def get(self, key: str) -> Reading | None:
        """Return a field's latest reading, if there is one."""
        return self.fields.get(key)

    @property
    def latest(self) -> datetime | None:
        """Return when the newest reading of any field was measured."""
        return max((reading.time for reading in self.fields.values()), default=None)


@dataclass(frozen=True, slots=True)
class Station:
    """A tide or current station.

    `code` is the number people know a station by, where that isn't its ID.
    `depth` is how far below the surface a current station's depth bin is.
    """

    id: str
    name: str
    latitude: float
    longitude: float
    code: str | None = None
    depth: float | None = None


@dataclass(frozen=True, slots=True)
class TideEvent:
    """A high or low tide, in meters above the predictions' datum."""

    time: datetime
    height: float
    high: bool


@dataclass(frozen=True, slots=True)
class Tides:
    """A source's tide predictions. Some stations have no hourly heights.

    `datum` is what heights are measured from: a chart datum such as "MLLW",
    "CD" or "LAT", or "MSL" for the ocean model's rough curve. `name` is the
    station a provider chose, for sources found by position, and `notice` is
    a credit the provider asks to be shown with its data.
    """

    station: str
    events: tuple[TideEvent, ...]
    hourly: tuple[tuple[datetime, float], ...] = ()
    datum: str = "MLLW"
    name: str | None = None
    notice: str | None = None


@dataclass(frozen=True, slots=True)
class TextPeriod:
    """One period of a forecaster's written marine forecast.

    `name` and `text` are by language, such as {"en": "Tonight"}: the NWS
    writes in English, ECCC in English and French. `dates` are the local
    dates the period is about.
    """

    name: Mapping[str, str]
    text: Mapping[str, str]
    dates: tuple[date, ...]

    def as_dict(self) -> dict[str, Any]:
        """Return the period as JSON-ready data."""
        return {
            "name": dict(self.name),
            "text": dict(self.text),
            "dates": [day.isoformat() for day in self.dates],
        }


@dataclass(frozen=True, slots=True)
class MarineText:
    """A forecaster's written marine forecast for a zone or area.

    `provider` is "nws" or "eccc", and `issued` when the forecast was written.
    """

    provider: str
    issued: datetime
    periods: tuple[TextPeriod, ...]

    def on(self, day: date) -> list[TextPeriod]:
        """Return the periods about a local date, in order."""
        return [period for period in self.periods if day in period.dates]


def turning_points(hourly: Sequence[tuple[datetime, float]]) -> tuple[TideEvent, ...]:
    """Return the highs and lows of hourly heights.

    Each is placed on the parabola through its hour and the hours either
    side, so its time falls between the hours. Where hours are missing, the
    parabola can't be placed, so no turn is found across the gap.
    """
    events = []
    for before, here, after in zip(hourly, hourly[1:], hourly[2:], strict=False):
        if here[0] - before[0] != after[0] - here[0]:
            continue
        rise, fall = here[1] - before[1], after[1] - here[1]
        if (rise > 0 >= fall) or (rise < 0 <= fall):
            curve = before[1] - 2 * here[1] + after[1]
            shift = (before[1] - after[1]) / (2 * curve) if curve else 0.0
            events.append(
                TideEvent(
                    here[0] + (after[0] - here[0]) * shift,
                    here[1] - (before[1] - after[1]) * shift / 4,
                    high=rise > 0,
                )
            )
    return tuple(events)


async def fetch_json(
    session: aiohttp.ClientSession,
    url: str,
    params: Mapping[str, str | int | float] | None = None,
    *,
    headers: Mapping[str, str] | None = None,
    body: Any = None,
    most: int = MAX_BYTES,
) -> Any:
    """Return a URL's JSON, posting `body` as JSON if there is one.

    An empty answer, such as 204 No Content, is None. An answer over `most`
    bytes, and any other failure, raises ProviderError.
    """
    try:
        async with (
            asyncio.timeout(TIMEOUT),
            session.request(
                "GET" if body is None else "POST",
                url,
                params=params,
                json=body,
                headers={"User-Agent": USER_AGENT, **(headers or {})},
            ) as response,
        ):
            if response.status >= 400:
                detail = await _error_detail(response)
                error = NotFoundError if response.status == 404 else ProviderError
                raise error(f"{url} returned {response.status}: {detail}")
            text = await read_body(response, most, url)
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise ProviderError(f"{url}: {str(err) or type(err).__name__}") from err
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except ValueError as err:
        raise ProviderError(f"{url}: {err}") from err


async def fetch_bytes(
    session: aiohttp.ClientSession,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    limit: int | None = None,
    most: int = MAX_BYTES,
    wait: float = TIMEOUT,
) -> bytes:
    """Return a URL's body, or its first `limit` bytes. Failures raise ProviderError.

    A server that ignores a Range header sends the whole file, so the limit
    also stops reading early. Without a limit, a body over `most` bytes is
    an error.
    """
    try:
        async with (
            asyncio.timeout(wait),
            session.get(
                url, headers={"User-Agent": USER_AGENT, **(headers or {})}
            ) as response,
        ):
            if response.status >= 400:
                raise ProviderError(f"{url} returned {response.status}")
            if limit is None:
                return await read_body(response, most, url)
            stream = response.content
            chunks: list[bytes] = []
            remaining = limit
            while remaining > 0 and (chunk := await stream.read(remaining)):
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise ProviderError(f"{url}: {str(err) or type(err).__name__}") from err


async def read_body(response: aiohttp.ClientResponse, most: int, name: str) -> bytes:
    """Return a response's body, raising ProviderError once it's over `most` bytes.

    `name` says where it came from, for the error.
    """
    stream = response.content
    chunks: list[bytes] = []
    size = 0
    while chunk := await stream.read(_CHUNK):
        size += len(chunk)
        if size > most:
            raise ProviderError(f"{name} sent more than {most:,} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


async def _error_detail(response: aiohttp.ClientResponse) -> str:
    """Return the start of an error's body, for its message."""
    try:
        start = await response.content.read(ERROR_BYTES)
    except aiohttp.ClientError, TimeoutError:
        return ""
    return start.decode("utf-8", "replace")[:200]


def from_unix(seconds: float) -> datetime:
    """Return an aware UTC time from Unix seconds; one out of range is a ValueError."""
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError) as err:
        raise ValueError(f"{seconds} is out of range") from err


def parse_time(value: str) -> datetime:
    """Return an ISO 8601 time, which must give its offset from UTC.

    A time without one can't be placed, so it's a ValueError.
    """
    when = datetime.fromisoformat(value)
    if when.utcoffset() is None:
        raise ValueError(f"{value} has no offset from UTC")
    return when


def finite(value: Any) -> float | None:
    """Return a number as a float, or None if it's NaN or infinite.

    Anything that isn't a number raises ValueError or TypeError.
    """
    number = float(value)
    return number if math.isfinite(number) else None


def end_of_next_day(when: datetime, zone: tzinfo) -> datetime:
    """Return the end of the local day after `when`: midnight two days on."""
    return datetime.combine(
        when.astimezone(zone).date() + timedelta(days=2), time(), zone
    )
