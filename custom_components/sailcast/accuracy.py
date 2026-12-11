"""How each model's day-ahead wind did lately at a spot, against what was measured.

Once a day, for each spot with wind readings, SailCast asks Open-Meteo's
Previous Runs API what each model forecast a day ahead for the past two
weeks, where the readings come from, and compares every hour with the mean
of the readings in that hour: from your sensors' hourly statistics in the
recorder, else the buoy's 45-day file, else the airport's reports. A buoy's
wind is scaled to 10 m first, as the forecast is; your sensors are taken to
be at the spot and an airport's reports are 10 m up already.

It's shown, not used: the forecast is still the models' median, and no
rating changes. It's for seeing how far to trust the numbers at each spot.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
import statistics
from typing import Any, Final

from .providers import Reading
from .providers.open_meteo import MODELS, Forecast

HOUR: Final = timedelta(hours=1)
HALF_HOUR: Final = timedelta(minutes=30)
# Fewer hours than this to compare says too little.
FEWEST_HOURS: Final = 72


@dataclass(frozen=True, slots=True)
class Score:
    """How far off a forecast was on average (kt), and which way.

    `bias` is the forecast less the measured wind: positive when it read high.
    """

    error: float
    bias: float


@dataclass(frozen=True, slots=True)
class Accuracy:
    """How the models did at one spot, against one source of readings.

    `models` are by model ID, as in open_meteo.MODELS, and `median` is the
    forecast SailCast gives: the models' median.
    """

    kind: str
    station: str | None
    start: datetime
    end: datetime
    hours: int
    made: datetime
    median: Score
    models: Mapping[str, Score]

    def as_dict(self) -> dict[str, Any]:
        """Return it as JSON-ready data, rounded to a tenth of a knot."""
        return {
            "kind": self.kind,
            "station": self.station,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "hours": self.hours,
            "made": self.made.isoformat(),
            "median": _score_dict(self.median),
            "models": {
                model: _score_dict(score) for model, score in self.models.items()
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Accuracy:
        """Return one saved with as_dict."""
        return cls(
            kind=data["kind"],
            station=data["station"],
            start=datetime.fromisoformat(data["start"]),
            end=datetime.fromisoformat(data["end"]),
            hours=int(data["hours"]),
            made=datetime.fromisoformat(data["made"]),
            median=Score(**data["median"]),
            models={model: Score(**score) for model, score in data["models"].items()},
        )


def _score_dict(score: Score) -> dict[str, float]:
    return {"error": round(score.error, 1), "bias": round(score.bias, 1)}


def hourly(readings: Sequence[Reading]) -> dict[datetime, float]:
    """Return the mean of the readings within half an hour of each hour."""
    by_hour: dict[datetime, list[float]] = {}
    for reading in readings:
        moved = reading.time + HALF_HOUR
        hour = moved.replace(minute=0, second=0, microsecond=0)
        by_hour.setdefault(hour, []).append(reading.value)
    return {hour: sum(values) / len(values) for hour, values in by_hour.items()}


def compare(
    forecast: Forecast,
    measured: Mapping[datetime, float],
    *,
    kind: str,
    station: str | None,
    now: datetime,
) -> Accuracy | None:
    """Return how each model and their median did, over the hours all can be compared.

    An hour counts when it's measured and every model that forecast it at
    all in these weeks has a value, so each model is judged on the same
    hours. A model with no values here at all, such as one that doesn't
    cover the place, is left out.
    """
    series = forecast.values["wind_speed_10m"]
    present = [
        index
        for index, values in enumerate(series)
        if any(value is not None for value in values)
    ]
    if not present:
        return None
    errors: dict[int, list[float]] = {index: [] for index in present}
    median_errors: list[float] = []
    times = []
    for hour, when in enumerate(forecast.times):
        if when >= now or (observed := measured.get(when)) is None:
            continue
        values = [series[index][hour] for index in present]
        if any(value is None for value in values):
            continue
        known = [value for value in values if value is not None]
        for index, value in zip(present, known, strict=True):
            errors[index].append(value - observed)
        median_errors.append(statistics.median(known) - observed)
        times.append(when)
    if len(times) < FEWEST_HOURS:
        return None
    return Accuracy(
        kind=kind,
        station=station,
        start=times[0],
        end=times[-1] + HOUR,
        hours=len(times),
        made=now,
        median=_score(median_errors),
        models={MODELS[index]: _score(errors[index]) for index in present},
    )


def _score(differences: Sequence[float]) -> Score:
    return Score(
        error=sum(abs(value) for value in differences) / len(differences),
        bias=sum(differences) / len(differences),
    )
