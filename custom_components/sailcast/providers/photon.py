"""Place search for the spot editor, from Photon's OpenStreetMap search.

Photon (photon.komoot.io) finds towns and also bays, harbors, marinas and
beaches by name, nearest the pin first. It's free with fair use: SailCast
asks only when someone searches in the spot editor. Its data is
© OpenStreetMap contributors, under the ODbL.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

import aiohttp

from . import ProviderError, fetch_json

SEARCH_URL: Final = "https://photon.komoot.io/api/"
# The languages Photon names places in; others get each place's own name.
LANGUAGES: Final = ("en", "de", "fr", "it")
LIMIT: Final = 6
# Places near the pin come first, without leaving out a far one asked for.
LOCATION_BIAS: Final = 0.3
# The parts of an address that say where a place is, smallest first.
DETAIL: Final = ("city", "county", "state", "country")


@dataclass(frozen=True, slots=True)
class Place:
    """A place found by name, and where it is."""

    name: str
    detail: str
    latitude: float
    longitude: float

    def as_dict(self) -> dict[str, Any]:
        """Return it as JSON-ready data."""
        return {
            "name": self.name,
            "detail": self.detail,
            "latitude": self.latitude,
            "longitude": self.longitude,
        }


async def async_search(
    session: aiohttp.ClientSession,
    query: str,
    *,
    latitude: float,
    longitude: float,
    language: str,
) -> list[Place]:
    """Return the places that match a name, nearest the pin first."""
    params: dict[str, str | int | float] = {
        "q": query,
        "limit": LIMIT,
        "lat": round(latitude, 2),
        "lon": round(longitude, 2),
        "location_bias_scale": LOCATION_BIAS,
    }
    if (code := language.partition("-")[0].lower()) in LANGUAGES:
        params["lang"] = code
    return parse_places(await fetch_json(session, SEARCH_URL, params))


def parse_places(payload: Any) -> list[Place]:
    """Return the places in Photon's GeoJSON answer, without repeats."""
    if not isinstance(payload, dict) or not isinstance(
        features := payload.get("features"), list
    ):
        raise ProviderError("Photon's answer has no places")
    places: list[Place] = []
    for feature in features:
        properties = feature.get("properties") or {}
        coordinates: list[Any] = (feature.get("geometry") or {}).get(
            "coordinates"
        ) or []
        name = properties.get("name")
        if not name or len(coordinates) != 2:
            continue
        parts: list[str] = []
        for key in DETAIL:
            part = properties.get(key)
            if part and part != name and part not in parts:
                parts.append(part)
        place = Place(
            name=name,
            detail=", ".join(parts),
            latitude=round(float(coordinates[1]), 5),
            longitude=round(float(coordinates[0]), 5),
        )
        if all(
            (item.name, item.detail) != (place.name, place.detail) for item in places
        ):
            places.append(place)
    return places
