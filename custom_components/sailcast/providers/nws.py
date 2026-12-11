"""The US National Weather Service: marine warnings, zones and written forecasts.

Alerts are fetched by marine zone, one request for every zone. A point query
only matches zones that contain the point, so a pin near the shore can miss
its zone. Then the nearest of the forecast office's coastal zones is used,
measured from each one's outline.
Lakes without a marine zone get the alerts for the pin itself, such as a
Lake Wind Advisory, which also catches storm warnings drawn around it.

A coastal marine zone also has the forecaster's written forecast, in periods
such as "Tonight" and "Fri Night". Open-water zones have none.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
import re
from typing import Any, Final
from urllib.parse import quote

import aiohttp

from ..geo import distance_to_area_km
from ..timeline import Alert
from . import (
    MarineText,
    NotFoundError,
    ProviderError,
    TextPeriod,
    end_of_next_day,
    fetch_json,
    parse_time,
)

API: Final = "https://api.weather.gov"
HEADERS: Final = {"Accept": "application/geo+json"}
# NWS's list of zones says nothing of where they are, so every one of the
# office's zones is measured. Outlines are large, so a few at a time.
ZONES_AT_ONCE: Final = 4
# The words a period's name can say its day with.
WEEKDAY_WORDS: Final = {
    word: number
    for number, words in enumerate(
        (
            ("mon", "monday"),
            ("tue", "tues", "tuesday"),
            ("wed", "wednesday"),
            ("thu", "thur", "thurs", "thursday"),
            ("fri", "friday"),
            ("sat", "saturday"),
            ("sun", "sunday"),
        )
    )
    for word in words
}
# Periods named for the day the forecast was written.
TODAY_WORDS: Final = ("today", "tonight", "this ", "overnight", "rest of")
NIGHT_WORDS: Final = ("night", "evening", "overnight")
# A forecast written before this local hour starts in the night before it.
DAWN_HOUR: Final = 6


@dataclass(frozen=True, slots=True)
class Zone:
    """A marine zone and how far a spot is from it."""

    id: str
    name: str
    distance_km: float


async def async_get_alerts(
    session: aiohttp.ClientSession, zones: Collection[str], local: tzinfo = UTC
) -> list[Alert]:
    """Return the active alerts for the zones; `local` is the time zone days end in."""
    payload = await fetch_json(
        session,
        f"{API}/alerts/active",
        {"zone": ",".join(sorted(zones))},
        headers=HEADERS,
    )
    return parse_alerts(payload, zones, local=local)


async def async_get_alerts_at(
    session: aiohttp.ClientSession,
    latitude: float,
    longitude: float,
    zone: str,
    local: tzinfo = UTC,
) -> list[Alert]:
    """Return the active alerts for a pin, all under the zone given."""
    payload = await fetch_json(
        session,
        f"{API}/alerts/active",
        {"point": f"{latitude:.4f},{longitude:.4f}"},
        headers=HEADERS,
    )
    return parse_alerts(payload, None, zone, local=local)


def parse_alerts(
    payload: Any,
    zones: Collection[str] | None,
    pin: str | None = None,
    *,
    local: tzinfo = UTC,
) -> list[Alert]:
    """Read alerts, one per zone they cover, or each once for a pin's alerts.

    Cancelled alerts, tests and exercises are left out. An alert runs from
    its onset (or when it took effect) to its end. One with no end is in
    force until further notice, and NWS stops listing it once it's over, so
    like Canada's warnings it runs to the end of the next day (in `local`)
    after it starts or its message expires, whichever is later. So does one
    whose end comes before its start, rather than never counting.
    """
    alerts: list[Alert] = []
    try:
        for feature in payload["features"]:
            props = feature["properties"]
            if props.get("status") != "Actual" or props.get("messageType") == "Cancel":
                continue
            start = parse_time(props.get("onset") or props["effective"])
            end = parse_time(ends) if (ends := props.get("ends")) else None
            if end is None or end <= start:
                expires = parse_time(props["expires"])
                end = end_of_next_day(max(start, expires), local)
            covered = (
                [pin]
                if pin
                else [zone for zone in props["geocode"]["UGC"] if zone in (zones or ())]
            )
            alerts.extend(
                Alert(
                    event=props["event"],
                    zone=zone,
                    start=start,
                    end=end,
                    headline=props.get("headline"),
                )
                for zone in covered
            )
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        raise ProviderError(f"Unexpected alerts: {err}") from err
    return alerts


async def async_marine_zones(
    session: aiohttp.ClientSession, latitude: float, longitude: float
) -> tuple[list[Zone], bool]:
    """Return the marine zones for a spot, nearest first, and whether it's covered.

    That's the zone the spot is in, or the forecast office's coastal zones.
    A spot is covered when the NWS forecasts for it, even with no marine
    zone, as on a lake inland. Outside the area the NWS covers, there's
    nothing.
    """
    point = f"{latitude:.4f},{longitude:.4f}"
    containing = await fetch_json(
        session, f"{API}/zones", {"type": "coastal", "point": point}, headers=HEADERS
    )
    if zones := [Zone(props["id"], props["name"], 0.0) for props in _zones(containing)]:
        return zones, True
    try:
        points = await fetch_json(session, f"{API}/points/{point}", headers=HEADERS)
    except ProviderError:
        # Points outside the US have no forecast office.
        return [], False
    found = points.get("properties") if isinstance(points, dict) else None
    office = found.get("cwa") if isinstance(found, dict) else None
    if not isinstance(office, str):
        return [], True
    listing = await fetch_json(
        session, f"{API}/zones", {"type": "coastal"}, headers=HEADERS
    )
    candidates = [
        props
        for props in _zones(listing)
        if isinstance(offices := props.get("cwa"), list) and office in offices
    ]
    limit = asyncio.Semaphore(ZONES_AT_ONCE)

    async def measure(props: dict[str, Any]) -> Zone | None:
        try:
            async with limit:
                shape = await fetch_json(
                    session,
                    f"{API}/zones/coastal/{quote(props['id'], safe='')}",
                    headers=HEADERS,
                )
            distance = distance_to_area_km(latitude, longitude, shape["geometry"])
        except ProviderError, KeyError, TypeError, ValueError:
            return None
        return Zone(props["id"], props["name"], distance)

    measured = await asyncio.gather(*(measure(props) for props in candidates))
    return sorted(
        (zone for zone in measured if zone), key=lambda zone: zone.distance_km
    ), True


def _zones(payload: Any) -> list[dict[str, Any]]:
    """Return the properties of a list of zones, each with its ID and name.

    An empty answer is no zones; one that isn't a list of zones is an error.
    """
    if payload is None:
        return []
    try:
        zones = [feature["properties"] for feature in payload["features"]]
    except (KeyError, TypeError) as err:
        raise ProviderError(f"Unexpected NWS zones: {err}") from err
    if not all(
        isinstance(props, dict)
        and isinstance(props.get("id"), str)
        and isinstance(props.get("name"), str)
        for props in zones
    ):
        raise ProviderError("Unexpected NWS zones")
    return zones


async def async_get_zone_forecast(
    session: aiohttp.ClientSession, zone: str
) -> MarineText | None:
    """Return a marine zone's written forecast, or None if the zone has none."""
    try:
        payload = await fetch_json(
            session,
            f"{API}/zones/forecast/{quote(zone, safe='')}/forecast",
            headers=HEADERS,
        )
    except NotFoundError:
        return None
    return parse_zone_forecast(payload)


def parse_zone_forecast(payload: Any) -> MarineText | None:
    """Read a zone's written forecast, with the local date of each period.

    Periods are named for the day they're about, such as "Fri Night", for
    the day it was written, such as "Tonight", or for a holiday, which comes
    the day after the night before it.
    """
    try:
        props = payload["properties"]
        issued = datetime.fromisoformat(props["updated"])
        periods = [
            (
                str(period["name"]).strip(),
                " ".join(str(period["detailedForecast"]).split()),
            )
            for period in props.get("periods") or ()
        ]
    except (KeyError, TypeError, ValueError) as err:
        raise ProviderError(f"Unexpected NWS zone forecast: {err}") from err
    if not periods:
        return None
    return MarineText(
        provider="nws",
        issued=issued.astimezone(UTC),
        periods=tuple(
            TextPeriod({"en": name}, {"en": text}, (day,))
            for (name, text), day in zip(
                periods,
                _period_dates([name for name, _ in periods], issued),
                strict=True,
            )
        ),
    )


def _period_dates(names: Sequence[str], issued: datetime) -> Iterator[date]:
    """Yield the local date each period is about, in order."""
    day = issued.date()
    after_night = False
    for name in names:
        low = name.lower()
        words = re.findall(r"[a-z]+", low)
        weekday = next(
            (WEEKDAY_WORDS[word] for word in words if word in WEEKDAY_WORDS), None
        )
        today = False
        if weekday is not None:
            day += timedelta(days=(weekday - day.weekday()) % 7)
        elif any(word in low for word in TODAY_WORDS):
            day = issued.date()
            today = True
        elif after_night:
            day += timedelta(days=1)
        # Tonight, in a forecast written after midnight, ends this morning.
        after_night = any(word in low for word in NIGHT_WORDS) and not (
            today and issued.hour < DAWN_HOUR
        )
        yield day
