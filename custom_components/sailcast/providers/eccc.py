"""Environment and Climate Change Canada: Canadian marine warnings and forecasts.

Marine warnings come with ECCC's marine forecast for each area, from its
GeoMet API. A spot uses a whole area, or one of its parts where the area is
split, such as Western Lake Ontario. An area is found by asking which areas
cover the pin. Warnings say only that they're in effect, with no start or
end, and the forecast they come with covers the rest of today and tomorrow,
so SailCast applies one from when it was issued to the end of tomorrow.
The written forecast itself, in English and French, is kept too: the regular
one for today and tomorrow, then a few days of wind.
Data Source: Environment and Climate Change Canada.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any, Final
from urllib.parse import quote

import aiohttp

from ..timeline import Alert
from . import (
    MarineText,
    ProviderError,
    TextPeriod,
    end_of_next_day,
    fetch_json,
    parse_time,
)

API: Final = "https://api.weather.gc.ca/collections/marineweather-realtime/items"
PREFIX: Final = "eccc"
# Canada's waters, roughly, so other places aren't asked.
AREA: Final = (41.5, 84.0, -142.0, -52.0)
# How far around the pin to look for areas, in degrees.
SEARCH: Final = (0.01, 0.1)
IN_EFFECT: Final = "IN EFFECT"
LANGUAGES: Final = ("en", "fr")
# The regular forecast's parts, in the order a marine forecast reads them;
# any others come after.
READING_ORDER: Final = ("wind", "weatherVisibility", "freezingSpray", "airTemperature")
DAY_NAMES: Final = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


@dataclass(frozen=True, slots=True)
class Area:
    """A marine forecast area, and its parts where it's split."""

    id: str
    name: str
    parts: tuple[str, ...] = ()


def covers(latitude: float, longitude: float) -> bool:
    """Return whether a position is near enough Canada to ask about."""
    south, north, west, east = AREA
    return south <= latitude <= north and west <= longitude <= east


async def async_areas_at(
    session: aiohttp.ClientSession, latitude: float, longitude: float
) -> list[Area]:
    """Return the marine areas covering a pin, or else those just around it."""
    for reach in SEARCH:
        payload = await fetch_json(
            session,
            API,
            {
                "f": "json",
                "skipGeometry": "true",
                "bbox": ",".join(
                    f"{value:.4f}"
                    for value in (
                        longitude - reach,
                        latitude - reach,
                        longitude + reach,
                        latitude + reach,
                    )
                ),
            },
        )
        if areas := parse_areas(payload):
            return areas
    return []


async def async_get_warnings(
    session: aiohttp.ClientSession, area: str, zone: tzinfo
) -> list[Alert]:
    """Return the warnings in effect in an area, each for its part, if split.

    Each alert's zone is the area, or the area and its part, such as
    "eccc:m0000144/Western Lake Ontario".
    """
    payload = await fetch_json(
        session, f"{API}/{quote(area, safe='')}", {"f": "json", "skipGeometry": "true"}
    )
    return parse_warnings(payload, area, zone)


def source(area: str, part: str | None = None) -> str:
    """Return the ID a spot's warnings are kept under, for an area or a part."""
    return f"{PREFIX}:{area}/{part}" if part else f"{PREFIX}:{area}"


def parse_areas(payload: Any) -> list[Area]:
    """Read the areas found, with their parts' names."""
    try:
        return [
            Area(
                feature["id"],
                feature["properties"]["area"]["value"]["en"],
                tuple(
                    location["name"]["en"]
                    for location in feature["properties"]["regularForecast"][
                        "locations"
                    ]
                    if location.get("name")
                ),
            )
            for feature in payload["features"]
        ]
    except (AttributeError, KeyError, TypeError) as err:
        raise ProviderError(f"Unexpected ECCC marine areas: {err}") from err


def parse_warnings(payload: Any, area: str, zone: tzinfo) -> list[Alert]:
    """Read the warnings in effect, from their issue to the end of the next day."""
    try:
        props = payload["properties"]
        issued = parse_time(props["lastUpdated"])
        end = end_of_next_day(issued, zone)
        alerts = []
        for location in (props.get("warnings") or {}).get("locations") or ():
            part = location["name"]["en"]
            for event in location.get("events") or ():
                if event["status"]["en"] != IN_EFFECT:
                    continue
                name = event["name"]["en"]
                alerts.append(
                    Alert(
                        event=name,
                        zone=source(area, part),
                        start=issued,
                        end=end,
                        headline=f"{name} in effect for {part}",
                    )
                )
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        raise ProviderError(f"Unexpected ECCC warnings for {area}: {err}") from err
    return alerts


async def async_get_forecast(
    session: aiohttp.ClientSession, area: str, part: str | None = None
) -> MarineText | None:
    """Return an area's written forecast, or its part's, where it's split."""
    payload = await fetch_json(
        session, f"{API}/{quote(area, safe='')}", {"f": "json", "skipGeometry": "true"}
    )
    return parse_forecast(payload, part)


def parse_forecast(payload: Any, part: str | None = None) -> MarineText | None:
    """Read the written forecast for an area, or one part of it.

    For a whole area that's split, each part's forecast is named for it. The
    regular forecast is about the day it's issued and the next; the extended
    one names its days, which come after the day it was issued and the next.
    It can be older than the regular forecast, so any day both cover is the
    regular forecast's.
    """
    try:
        props = payload["properties"]
        regular = props.get("regularForecast") or {}
        if not regular.get("issuedDatetimeLocal"):
            # A seasonal area out of season has no forecast.
            return None
        issued = datetime.fromisoformat(regular["issuedDatetimeLocal"])
        periods = _regular(regular.get("locations") or (), part, issued.date())
        extended = props.get("extendedForecast") or {}
        if extended.get("issuedDatetimeLocal"):
            covered = {day for period in periods for day in period.dates}
            after = datetime.fromisoformat(extended["issuedDatetimeLocal"]).date()
            periods += [
                period
                for period in _extended(
                    extended.get("locations") or (), part, after + timedelta(days=2)
                )
                if not covered.intersection(period.dates)
            ]
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        raise ProviderError(f"Unexpected ECCC marine forecast: {err}") from err
    if not periods:
        return None
    return MarineText("eccc", issued.astimezone(UTC), tuple(periods))


def _chosen(locations: Any, part: str | None) -> list[dict[str, Any]]:
    """Return the locations to read: the part's, or all of them."""
    if part is None:
        return list(locations)
    named = [item for item in locations if (item.get("name") or {}).get("en") == part]
    # A forecast that isn't split by part is the whole area's.
    return named or [item for item in locations if not item.get("name")]


def _words(value: Any) -> dict[str, str]:
    """Return a bilingual value's text by language, its spaces tidied."""
    return {
        language: " ".join(str(value[language]).split())
        for language in LANGUAGES
        if isinstance(value, dict) and value.get(language)
    }


def _regular(locations: Any, part: str | None, first: date) -> list[TextPeriod]:
    many = part is None and len(locations) > 1
    periods = []
    for location in _chosen(locations, part):
        condition = location.get("weatherCondition") or {}
        keys = sorted(
            (key for key in condition if key != "periodOfCoverage"),
            key=lambda key: (
                READING_ORDER.index(key) if key in READING_ORDER else len(READING_ORDER)
            ),
        )
        texts = [_words(condition[key]) for key in keys]
        text = {
            language: " ".join(item[language] for item in texts if language in item)
            for language in LANGUAGES
            if any(language in item for item in texts)
        }
        if not text:
            continue
        name = {
            language: words[:1].upper() + words[1:].rstrip(".")
            for language, words in _words(condition.get("periodOfCoverage")).items()
        }
        if many and (where := _words(location.get("name"))):
            name = {
                language: f"{where[language]}: {name.get(language, '')}".rstrip(": ")
                for language in where
            }
        periods.append(TextPeriod(name, text, (first, first + timedelta(days=1))))
    return periods


def _extended(locations: Any, part: str | None, after: date) -> list[TextPeriod]:
    chosen = _chosen(locations, part)
    if part is None and len(chosen) > 1:
        # A split area's extended forecast, by part, would say little more.
        chosen = chosen[:1]
    periods = []
    for location in chosen:
        for item in (location.get("weatherCondition") or {}).get(
            "forecastPeriods"
        ) or ():
            name = _words(item.get("name"))
            text = _words(item.get("value"))
            day = name.get("en", "").lower()
            if not text or day not in DAY_NAMES:
                continue
            when = after + timedelta(days=(DAY_NAMES.index(day) - after.weekday()) % 7)
            periods.append(TextPeriod(name, text, (when,)))
    return periods
