"""Diagnostics for an issue report, without showing where anyone sails.

Spot positions, names, notes, stations, sensors and marine zones can each point
to a place, so they're redacted along with people's names, linked users and
calendars. API keys are only said to be set. Errors keep their kind, the
service's host and the status, but not the addresses, which can hold a
station or a position, nor any station or zone a spot uses. Which provider a
spot's tides and warnings come from is kept: it shows the country at most.
A spot's last lightning strike shows when it was and how far away, not where.
"""

from __future__ import annotations

from collections.abc import Iterable
import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import alerts, tides
from .const import CONF_WORLDTIDES_KEY
from .coordinator import Observed, SailCastConfigEntry, stations
from .profiles import Spot
from .wind import DATA_WIND

TO_REDACT = {
    "airport",
    "buoy",
    "calendar",
    "current_station",
    "latitude",
    "longitude",
    "marine_zone",
    "name",
    "notes",
    "sensors",
    "source_names",
    "source_points",
    "tide_station",
    "user",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SailCastConfigEntry
) -> dict[str, Any]:
    """Return each source's status, the Open-Meteo calls used and the profiles."""
    data = entry.runtime_data
    results = data.results.data
    observed = data.sources.observations.data or Observed()
    now = dt_util.utcnow()
    hidden = _places(data.profiles.spots.values())
    strikes = data.saved.strikes.by_spot
    return {
        "profiles": async_redact_data(data.profiles.as_dict(), TO_REDACT),
        "worldtides_key_set": bool(entry.options.get(CONF_WORLDTIDES_KEY)),
        "worldtides_key_problem": data.sources.predictions.key_problem is not None,
        "sources": {
            source.name: {
                "last_update_success": source.last_update_success,
                "last_exception": safe_error(source.last_exception, hidden),
                "update_interval": source.update_interval.total_seconds()
                if source.update_interval
                else None,
            }
            for source in (*data.sources.all, data.sources.accuracy)
        },
        "open_meteo_calls_today": round(data.budget.today, 1),
        "planned_sails": len(data.planner.store.planned),
        # Counts and ages only: a grid's corners would show where it is.
        "wind_grids": [
            {
                "points": grid.area.rows * grid.area.cols,
                "spots": len(grid.area.spots),
                "fetched": grid.fetched.isoformat(),
            }
            for grid in (hass.data[DATA_WIND].grids if DATA_WIND in hass.data else [])
        ],
        # By kind only: a station's ID would show where it is.
        "readings": [
            {
                "kind": station.kind,
                "fields": sorted(readings.fields) if readings else [],
                "newest_minutes": (
                    round((now - newest).total_seconds() / 60)
                    if readings and (newest := readings.latest)
                    else None
                ),
                "forecast_there": key in observed.forecasts,
                "failing": key in data.sources.observations.failing,
            }
            for key, station in stations(data.profiles).items()
            for readings in [observed.readings.get(key)]
        ],
        "results": {
            "spots": [
                {
                    "hours": len(conditions.hours),
                    "days": len(conditions.days),
                    "tide_provider": (
                        tides.provider(source)
                        if (source := conditions.spot.tide_station)
                        else None
                    ),
                    "tide_datum": conditions.tides.datum if conditions.tides else None,
                    "tide_events": len(conditions.tide_events),
                    "warnings_provider": (
                        alerts.provider(source)
                        if (source := conditions.spot.marine_zone)
                        else None
                    ),
                    "warnings": [alert.event for alert in conditions.alerts],
                    "shoreline": (
                        {
                            "on_water": conditions.shoreline.on_water,
                            "measured": conditions.shoreline.measured.isoformat(),
                        }
                        if conditions.shoreline
                        else None
                    ),
                    "nudged": sorted(item.field for item in conditions.adjustments),
                    "wave_sources": sorted(
                        {
                            hour.wave_source
                            for hour in conditions.hours
                            if hour.wave_source
                        }
                    ),
                    "lightning": (
                        {
                            "time": strike.time.isoformat(),
                            "distance_km": round(strike.distance, 1),
                        }
                        if (strike := strikes.get(conditions.spot.id))
                        else None
                    ),
                }
                for conditions in results.conditions.values()
            ],
            "outlooks": len(results.outlooks),
        },
    }


def safe_error(error: BaseException | None, hidden: Iterable[str] = ()) -> str | None:
    """Return an error's kind and message, with addresses cut to their host.

    Numbers with several decimals, which could be a position, are hidden
    too, and so is each of `hidden`, such as the stations spots use.
    """
    if error is None:
        return None
    text = re.sub(r"https?://([^/\s?:]+)\S*", r"\1", str(error))
    for secret in sorted(hidden, key=len, reverse=True):
        text = text.replace(secret, "…")
    text = re.sub(r"-?\d+\.\d{3,}", "…", text)
    return f"{type(error).__name__}: {text}"[:300]


def _places(spots: Iterable[Spot]) -> set[str]:
    """Return the stations, zones and keys spots use, which could show a place."""
    found: set[str] = set()
    for spot in spots:
        values = (
            spot.tide_station,
            spot.current_station,
            spot.marine_zone,
            spot.buoy,
            spot.airport,
            tides.key(spot),
            alerts.key(spot),
            *spot.source_names.values(),
        )
        for value in values:
            if value and value not in (tides.WORLDTIDES, tides.MODEL, alerts.NWS):
                found.add(value)
                # A regional source's own ID, without its provider.
                found.add(value.partition(":")[2] or value)
    found.discard("")
    return found
