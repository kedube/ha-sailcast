"""Distances on the Earth's surface, in kilometers."""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
import math
from typing import Any

EARTH_RADIUS_KM = 6371.0
KM_PER_DEGREE = math.pi * EARTH_RADIUS_KM / 180
# The eight compass points, clockwise from north.
DIRECTIONS = ("n", "ne", "e", "se", "s", "sw", "w", "nw")
# A wind lighter than this has no direction worth giving.
CALM = 0.05

type Ring = Sequence[Sequence[float]]


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great-circle distance between two points."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def distance_to_area_km(lat: float, lon: float, geometry: dict[str, Any]) -> float:
    """Return how far a point is from a GeoJSON polygon, or 0 inside it.

    It works on a flat projection around the point, which is close enough for
    the few tens of kilometers that matter here. Longitudes go round the
    antimeridian the short way, so a point at 179.9° is near a polygon at
    -179.9°, and a ring that crosses it stays in one piece.
    """
    if geometry["type"] == "Polygon":
        polygons = [geometry["coordinates"]]
    elif geometry["type"] == "MultiPolygon":
        polygons = geometry["coordinates"]
    else:
        raise ValueError(f"Unsupported geometry {geometry['type']}")
    scale = math.cos(math.radians(lat))

    def project(ring: Ring) -> list[tuple[float, float]]:
        # The first corner is placed the short way from the point, and each
        # next one the short way from the corner before.
        projected = []
        east, previous = 0.0, lon
        for point in ring:
            east += (point[0] - previous + 180) % 360 - 180
            previous = point[0]
            projected.append(
                (east * scale * KM_PER_DEGREE, (point[1] - lat) * KM_PER_DEGREE)
            )
        return projected

    nearest = math.inf
    for polygon in polygons:
        rings = [project(ring) for ring in polygon]
        # GeoJSON allows an empty polygon, which is nowhere.
        if not rings:
            continue
        if _inside(rings[0]) and not any(_inside(hole) for hole in rings[1:]):
            return 0.0
        for ring in rings:
            for a, b in pairwise(ring):
                nearest = min(nearest, _to_segment(a, b))
    return nearest


def _inside(ring: Sequence[tuple[float, float]]) -> bool:
    """Return whether the origin is inside a ring, by ray casting."""
    inside = False
    for (x1, y1), (x2, y2) in pairwise(ring):
        if (y1 > 0) != (y2 > 0) and x1 + (x2 - x1) * -y1 / (y2 - y1) > 0:
            inside = not inside
    return inside


def _to_segment(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Return the distance from the origin to a line segment."""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length))
    return math.hypot(ax + t * dx, ay + t * dy)


def compass_point(direction: float) -> str:
    """Return the nearest of the eight compass points, such as "ne".

    A direction halfway between two points goes to the next one clockwise.
    """
    return DIRECTIONS[math.floor(direction % 360 / 45 + 0.5) % len(DIRECTIONS)]


def angle_between(a: float, b: float) -> float:
    """Return the angle between two directions, from 0 to 180 degrees."""
    difference = abs(a - b) % 360
    return 360 - difference if difference > 180 else difference


def relative_wind(
    speed: float, direction: float, current: float, toward: float
) -> tuple[float, float]:
    """Return the wind felt on water that moves, and the direction it comes from.

    The wind blows `speed` from `direction`, over the ground, and the water
    flows `current` toward `toward`, in the same units. Against the wind the
    current adds to it, with the wind it takes away, and across it the wind
    on the water veers or backs. In a dead calm the direction stays.
    """
    blowing = math.radians(direction)
    flowing = math.radians(toward)
    east = -speed * math.sin(blowing) - current * math.sin(flowing)
    north = -speed * math.cos(blowing) - current * math.cos(flowing)
    felt = math.hypot(east, north)
    if felt < CALM:
        return felt, direction
    return felt, math.degrees(math.atan2(-east, -north)) % 360


def mean_direction(values: Sequence[float | None]) -> float | None:
    """Return the average of compass directions, so 350° and 10° make 0°.

    Values that are missing or aren't numbers are left out, and with none
    left the direction isn't known.
    """
    known = [
        math.radians(value)
        for value in values
        if value is not None and math.isfinite(value)
    ]
    if not known:
        return None
    x = sum(math.cos(value) for value in known)
    y = sum(math.sin(value) for value in known)
    return math.degrees(math.atan2(y, x)) % 360
