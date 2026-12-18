"""Coordinators: one per data source, shared by every spot, and one for results.

The forecast is fetched hourly, marine data every three hours, the ensemble's
spread every six, tide and current predictions once a day (kept on disk), and
NWS warnings every five minutes. Buoys are read every 20 minutes and airports
every 30, with an hourly forecast where they are, and the forecaster's
written marine forecast hourly. How each model did lately at each spot is
worked out once a day (see accuracy.py), for the panel only. Whenever one of them
changes, and at the top of each hour, the results are worked out again in a
worker thread, with your own sensors' latest readings. So they are after a
lightning strike close to a spot, and when its half hour is over (see
lightning.py).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from functools import partial
import logging
from typing import Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from . import alerts as alert_sources, tides as tide_sources
from .accuracy import Accuracy, compare, hourly
from .briefing import DATA_BRIEFINGS, Briefings
from .const import CONF_WORLDTIDES_KEY, CURRENT_MODEL, DOMAIN
from .lightning import Strikes
from .limits import warning_until
from .nowcast import AIRPORT, BUOY, SENSORS, Observation, Strike
from .outlook import Results, SpotConditions, compute
from .planner import Planner
from .profiles import DayHours, Profiles, Spot
from .providers import (
    MarineText,
    ProviderError,
    Reading,
    Readings,
    TideEvent,
    Tides,
    ha_entity,
    metar,
    meteoalarm,
    ndbc,
    noaa_coops,
    open_meteo,
    worldtides,
)
from .providers.noaa_coops import CurrentEvent, Currents
from .regions import DATA_REGIONS, FIRST_RETRY, RETRY_AFTER, Regions
from .shoreline import DATA_SHORELINES, Shoreline, Shorelines
from .storage import SailCastStore
from .timeline import Alert, build, daylight, localize
from .watch import WindowWatch
from .wording import Wording

LOGGER = logging.getLogger(__package__)

FORECAST_INTERVAL: Final = timedelta(hours=1)
SLOW_FORECAST_INTERVAL: Final = timedelta(hours=3)
MARINE_INTERVAL: Final = timedelta(hours=3)
PREDICTION_INTERVAL: Final = timedelta(hours=1)
ALERT_INTERVAL: Final = timedelta(minutes=5)
TEXT_INTERVAL: Final = timedelta(hours=1)
# A written forecast is shown for this long after it was issued, even while
# a newer one can't be fetched; after that it's too old to go by.
TEXT_KEPT: Final = timedelta(days=1)
# How long a warnings update waits for MeteoAlarm's regions, in seconds. The
# first download can take minutes, so it carries on in the background.
REGIONS_WAIT: Final = 10
SPREAD_INTERVAL: Final = timedelta(hours=6)
# Readings are checked this often; each kind is fetched on its own schedule.
OBSERVATION_INTERVAL: Final = timedelta(minutes=10)
BUOY_EVERY: Final = timedelta(minutes=20)
AIRPORT_EVERY: Final = timedelta(minutes=30)
NEARBY_EVERY: Final = timedelta(hours=1)
BUOY_MARINE_EVERY: Final = timedelta(hours=3)
DAYS: Final = 7

# Open-Meteo's free tier allows 10,000 calls a day per IP address, shared with
# anything else on it, such as Home Assistant's own Open-Meteo weather.
SLOW_DOWN_AT: Final = 8000

STORAGE_VERSION: Final = 1
STORAGE_KEY: Final = f"{DOMAIN}.predictions"
SAVED_KEY: Final = f"{DOMAIN}.sources"
# Changes to what's saved are written this long after the last one, in seconds.
SAVE_DELAY: Final = 30.0
# A refused WorldTides key is tried again this long after it was refused.
KEY_RETRY: Final = timedelta(hours=6)
# A newer reading moves on when a source was last heard from in steps this
# long, so the times aren't written to disk with every reading.
HEARD_STEP: Final = timedelta(hours=1)

ACCURACY_KEY: Final = f"{DOMAIN}.accuracy"
# How often to check whether a spot's accuracy is due, and how often it is.
ACCURACY_INTERVAL: Final = timedelta(hours=6)
ACCURACY_EVERY: Final = timedelta(days=1)

DATA_SAVED: HassKey[Saved] = HassKey(f"{DOMAIN}_saved")


@dataclass
class Budget:
    """Open-Meteo calls counted so far today (UTC).

    It's saved, so reloading the entry after a settings change or restarting
    Home Assistant doesn't start the count again. `on_change` is told of
    each call counted.
    """

    day: date | None = None
    calls: float = 0.0
    on_change: Callable[[], None] | None = field(
        default=None, repr=False, compare=False
    )

    def add(self, calls: float) -> None:
        """Count calls, starting again each day."""
        today = dt_util.utcnow().date()
        if today != self.day:
            self.day, self.calls = today, 0.0
        self.calls += calls
        if self.on_change:
            self.on_change()

    @property
    def today(self) -> float:
        """Return the calls counted today."""
        return self.calls if self.day == dt_util.utcnow().date() else 0.0


class Saved:
    """What SailCast keeps about its sources through reloads and restarts.

    The Open-Meteo calls counted today; when each buoy, airport and sensor
    was last heard from, or first watched (`heard`); since when sources have
    failed, by source and then by key (`failing`); the last warnings,
    each with the source that gave it, so a warning stays while its source
    is down even after a restart; and each spot's latest close lightning
    strike, for the half hour it counts. One is shared by every SailCast
    entry.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Set up what's saved; call async_load before using it."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, SAVED_KEY)
        self._loaded = False
        self.budget = Budget(on_change=self.async_changed)
        self.heard: dict[str, datetime] = {}
        # The newest reading of each source while SailCast runs; `heard` is
        # saved only when it moves on an hour, so this keeps the exact time.
        self._latest: dict[str, datetime] = {}
        self.failing: dict[str, dict[str, datetime]] = {}
        self.warnings: tuple[tuple[str, Alert], ...] = ()
        self.strikes = Strikes(on_change=self.async_changed)

    async def async_load(self) -> None:
        """Read what was saved, the first time only."""
        if self._loaded:
            return
        self._loaded = True
        stored = await self._store.async_load()
        if not stored:
            return
        try:
            budget = stored.get("budget") or {}
            day = date.fromisoformat(budget["day"]) if budget else None
            calls = float(budget["calls"]) if budget else 0.0
            heard = {
                key: _aware(datetime.fromisoformat(when))
                for key, when in stored.get("heard", {}).items()
            }
            failing = {
                source: {
                    key: _aware(datetime.fromisoformat(when))
                    for key, when in since.items()
                }
                for source, since in stored.get("failing", {}).items()
            }
            warnings = tuple(
                (item["source"], _alert(item)) for item in stored.get("warnings", ())
            )
            strikes = {
                spot: Strike(
                    float(item["distance"]),
                    _aware(datetime.fromisoformat(item["time"])),
                )
                for spot, item in stored.get("strikes", {}).items()
            }
        except AttributeError, KeyError, TypeError, ValueError:
            LOGGER.warning("Ignoring unreadable saved source times and warnings")
            return
        if day is not None and day == dt_util.utcnow().date():
            self.budget.day, self.budget.calls = day, calls
        self.heard, self.failing, self.warnings = heard, failing, warnings
        self.strikes.by_spot = strikes

    @callback
    def heard_from(self, key: str, when: datetime | None, now: datetime) -> datetime:
        """Note a source's newest reading, and return when it was last heard from.

        A source never heard from counts from when it was first watched. The
        time saved moves on an hour at a time, to save seldom, but the exact
        newest reading is kept while SailCast runs, so a source that goes
        quiet counts from its last reading.
        """
        if when is not None and (
            (latest := self._latest.get(key)) is None or when > latest
        ):
            self._latest[key] = when
        kept = self.heard.get(key)
        if kept is None or (when is not None and when - kept >= HEARD_STEP):
            kept = self.heard[key] = when or now
            self.async_changed()
        latest = self._latest.get(key)
        return max(kept, latest) if latest else kept

    @callback
    def keep_heard(self, keys: set[str]) -> None:
        """Forget when sources no longer used were heard from."""
        for key in self._latest.keys() - keys:
            del self._latest[key]
        if gone := self.heard.keys() - keys:
            for key in gone:
                del self.heard[key]
            self.async_changed()

    @callback
    def async_changed(self) -> None:
        """Save soon."""
        self._store.async_delay_save(self._data, SAVE_DELAY)

    async def async_remove(self) -> None:
        """Delete the file and forget all but today's calls, when SailCast is deleted.

        The calls counted today stay, since Open-Meteo still counts them.
        """
        self.heard.clear()
        for since in self.failing.values():
            since.clear()
        self.warnings = ()
        self.strikes.by_spot.clear()
        await self._store.async_remove()

    def _data(self) -> dict[str, Any]:
        budget = self.budget
        return {
            "budget": {"day": budget.day.isoformat(), "calls": budget.calls}
            if budget.day
            else None,
            "heard": {key: when.isoformat() for key, when in self.heard.items()},
            "failing": {
                source: {key: when.isoformat() for key, when in since.items()}
                for source, since in self.failing.items()
                if since
            },
            "warnings": [
                {"source": source} | _alert_data(alert)
                for source, alert in self.warnings
            ],
            "strikes": self.strikes.as_data(dt_util.utcnow()),
        }


def get_saved(hass: HomeAssistant) -> Saved:
    """Return what SailCast keeps about its sources, making it the first time."""
    if (saved := hass.data.get(DATA_SAVED)) is None:
        saved = hass.data[DATA_SAVED] = Saved(hass)
    return saved


class SourceCoordinator[DataT](DataUpdateCoordinator[DataT]):
    """Fetches one source for every spot."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        name: str,
        interval: timedelta,
    ) -> None:
        """Set up the source."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"SailCast {name}",
            update_interval=interval,
            always_update=False,
        )
        self.entry = entry
        self.profiles = profiles
        self.session = async_get_clientsession(hass)
        self.saved = get_saved(hass)


class ForecastCoordinator(SourceCoordinator[dict[str, open_meteo.Forecast]]):
    """The models' forecast for every spot, in one request."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        budget: Budget,
    ) -> None:
        """Set up the forecast."""
        super().__init__(hass, entry, profiles, "forecast", FORECAST_INTERVAL)
        self.budget = budget
        # When the forecast in use was fetched.
        self.fetched: datetime | None = None

    async def _async_update_data(self) -> dict[str, open_meteo.Forecast]:
        spots = list(self.profiles.spots.values())
        if not spots:
            return {}
        try:
            forecasts = await open_meteo.async_get_forecast(
                self.session, [(spot.latitude, spot.longitude) for spot in spots]
            )
        except ProviderError as err:
            raise UpdateFailed(f"Couldn't get the forecast: {err}") from err
        self.budget.add(open_meteo.forecast_calls(len(spots)))
        self.fetched = dt_util.utcnow()
        self.update_interval = (
            SLOW_FORECAST_INTERVAL
            if self.budget.today >= SLOW_DOWN_AT
            else FORECAST_INTERVAL
        )
        return {
            spot.id: forecast for spot, forecast in zip(spots, forecasts, strict=True)
        }


class MarineCoordinator(SourceCoordinator[dict[str, open_meteo.Marine]]):
    """Waves and water temperature for the spots on open water.

    `failing` says since when the request has failed, under "marine", for
    a repair issue; it's saved, so a reload doesn't start it again.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        budget: Budget,
    ) -> None:
        """Set up marine data."""
        super().__init__(hass, entry, profiles, "marine", MARINE_INTERVAL)
        self.budget = budget
        self.failing = self.saved.failing.setdefault("marine", {})

    async def _async_update_data(self) -> dict[str, open_meteo.Marine]:
        spots = [spot for spot in self.profiles.spots.values() if spot.open_water]
        if not spots:
            self._recovered()
            return {}
        try:
            marine = await open_meteo.async_get_marine(
                self.session, [(spot.latitude, spot.longitude) for spot in spots]
            )
        except ProviderError as err:
            if "marine" not in self.failing:
                self.failing["marine"] = dt_util.utcnow()
                self.saved.async_changed()
            raise UpdateFailed(f"Couldn't get marine data: {err}") from err
        self.budget.add(open_meteo.marine_calls(len(spots)))
        self._recovered()
        return {spot.id: data for spot, data in zip(spots, marine, strict=True)}

    def _recovered(self) -> None:
        if self.failing.pop("marine", None):
            self.saved.async_changed()


@dataclass(frozen=True, slots=True)
class Predictions:
    """Tide predictions by station or pin (see tides.key), and currents by station."""

    tides: dict[str, Tides] = field(default_factory=dict)
    currents: dict[str, Currents] = field(default_factory=dict)


class SpreadCoordinator(SourceCoordinator[dict[str, open_meteo.Spread]]):
    """The ECMWF ensemble's wind spread at every spot, in one request."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        budget: Budget,
    ) -> None:
        """Set up the spread."""
        super().__init__(hass, entry, profiles, "spread", SPREAD_INTERVAL)
        self.budget = budget

    async def _async_update_data(self) -> dict[str, open_meteo.Spread]:
        spots = list(self.profiles.spots.values())
        if not spots:
            return {}
        try:
            spreads = await open_meteo.async_get_spread(
                self.session, [(spot.latitude, spot.longitude) for spot in spots]
            )
        except ProviderError as err:
            raise UpdateFailed(f"Couldn't get the ensemble's spread: {err}") from err
        self.budget.add(open_meteo.spread_calls(len(spots)))
        return {spot.id: spread for spot, spread in zip(spots, spreads, strict=True)}


@dataclass(frozen=True, slots=True)
class Station:
    """A buoy or airport a spot reads, and where it is, if that's known."""

    kind: str
    id: str
    position: tuple[float, float] | None = None

    @property
    def key(self) -> str:
        """Return the key its readings are kept under."""
        return f"{self.kind}:{self.id}"


def stations(profiles: Profiles) -> dict[str, Station]:
    """Return every spot's buoy and airport, by key."""
    found: dict[str, Station] = {}
    for spot in profiles.spots.values():
        for kind, station in ((BUOY, spot.buoy), (AIRPORT, spot.airport)):
            if station:
                item = Station(kind, station, spot.source_points.get(kind))
                found.setdefault(item.key, item)
    return found


@dataclass(frozen=True, slots=True)
class Observed:
    """The latest readings at each buoy and airport, and the forecast there.

    Each is kept by station key, such as "buoy:46258".
    """

    readings: dict[str, Readings] = field(default_factory=dict)
    forecasts: dict[str, open_meteo.Forecast] = field(default_factory=dict)
    marine: dict[str, open_meteo.Marine] = field(default_factory=dict)


class ObservationCoordinator(SourceCoordinator[Observed]):
    """Readings from every spot's buoy and airport, and the forecast where they are.

    Each kind is fetched on its own schedule. `failing` says since when a
    station's readings couldn't be fetched, for diagnostics; the repair
    issues go by when each was last heard from, which `Saved` keeps. A
    buoy's wind and gusts are scaled to 10 m from its anemometer's height,
    which is looked up once.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        budget: Budget,
    ) -> None:
        """Set up the readings."""
        super().__init__(hass, entry, profiles, "readings", OBSERVATION_INTERVAL)
        self.budget = budget
        self.failing: dict[str, datetime] = {}
        self._fetched: dict[str, datetime] = {}
        # Each buoy's anemometer height above the water, None if NDBC doesn't say.
        self._heights: dict[str, float | None] = {}

    def _due(self, key: str, every: timedelta, now: datetime) -> bool:
        fetched = self._fetched.get(key)
        return fetched is None or now - fetched >= every

    async def _async_update_data(self) -> Observed:
        now = dt_util.utcnow()
        wanted = stations(self.profiles)
        if not wanted:
            return Observed()
        old = self.data or Observed()
        readings = {k: v for k, v in old.readings.items() if k in wanted}
        attempts = failures = 0
        for station in wanted.values():
            if station.kind != BUOY or not self._due(station.key, BUOY_EVERY, now):
                continue
            attempts += 1
            try:
                found = await ndbc.async_get_readings(self.session, station.id)
            except ProviderError as err:
                failures += 1
                LOGGER.debug("Couldn't read buoy %s: %s", station.id, err)
                self.failing.setdefault(station.key, now)
                continue
            readings[station.key] = ndbc.at_standard_height(
                found, await self.async_height(station.id)
            )
            self._fetched[station.key] = now
            self.failing.pop(station.key, None)
        airports = [station for station in wanted.values() if station.kind == AIRPORT]
        if airports and self._due(AIRPORT, AIRPORT_EVERY, now):
            attempts += 1
            try:
                reports = await metar.async_get_reports(
                    self.session, [station.id for station in airports]
                )
            except ProviderError as err:
                failures += 1
                LOGGER.debug("Couldn't get airport reports: %s", err)
                reports = None
            else:
                self._fetched[AIRPORT] = now
            for station in airports:
                if reports and station.id in reports:
                    readings[station.key] = reports[station.id]
                    self.failing.pop(station.key, None)
                else:
                    self.failing.setdefault(station.key, now)
        if attempts and failures == attempts:
            raise UpdateFailed("Couldn't get readings from any buoy or airport")
        forecasts, marine = await self._async_forecasts(wanted, old, now)
        return Observed(readings, forecasts, marine)

    async def async_height(self, buoy: str) -> float | None:
        """Return a buoy's anemometer height, looking it up the first time.

        A page that couldn't be fetched is asked for again next time.
        """
        if buoy not in self._heights:
            try:
                self._heights[buoy] = await ndbc.async_anemometer_height(
                    self.session, buoy
                )
            except ProviderError as err:
                LOGGER.debug("Couldn't look up buoy %s's anemometer: %s", buoy, err)
                return None
        return self._heights[buoy]

    async def _async_forecasts(
        self, wanted: dict[str, Station], old: Observed, now: datetime
    ) -> tuple[dict[str, open_meteo.Forecast], dict[str, open_meteo.Marine]]:
        """Return the forecast at each placed station, fetching it when due."""
        placed = {
            station.key: station.position
            for station in wanted.values()
            if station.position is not None
        }
        buoys = {
            key: position
            for key, position in placed.items()
            if wanted[key].kind == BUOY
        }
        airports = {
            key: position
            for key, position in placed.items()
            if wanted[key].kind == AIRPORT
        }
        forecasts = {k: v for k, v in old.forecasts.items() if k in placed}
        marine = {k: v for k, v in old.marine.items() if k in buoys}
        every = NEARBY_EVERY * 3 if self.budget.today >= SLOW_DOWN_AT else NEARBY_EVERY
        # Buoys are on the water, so their forecast comes from the sea, as the
        # spots' does; airports' comes from land. That takes a request each.
        for kind, group in ((BUOY, buoys), (AIRPORT, airports)):
            if not group or not (
                self._due(f"nearby:{kind}", every, now)
                or group.keys() - forecasts.keys()
            ):
                continue
            try:
                found = await open_meteo.async_get_nearby(
                    self.session, list(group.values()), sea=kind == BUOY
                )
            except ProviderError as err:
                LOGGER.debug("Couldn't get the forecast at the %ss: %s", kind, err)
            else:
                self.budget.add(open_meteo.nearby_calls(len(group)))
                self._fetched[f"nearby:{kind}"] = now
                forecasts.update(zip(group, found, strict=True))
        if buoys and (
            self._due("buoy_marine", BUOY_MARINE_EVERY, now)
            or buoys.keys() - marine.keys()
        ):
            try:
                found_marine = await open_meteo.async_get_buoy_marine(
                    self.session, list(buoys.values())
                )
            except ProviderError as err:
                LOGGER.debug("Couldn't get marine data at buoys: %s", err)
            else:
                self.budget.add(open_meteo.buoy_calls(len(buoys)))
                self._fetched["buoy_marine"] = now
                marine = dict(zip(buoys, found_marine, strict=True))
        return forecasts, marine


class PredictionCoordinator(SourceCoordinator[Predictions]):
    """Tide and current predictions, fetched once a day and kept on disk.

    Providers throttle heavy users, so each station is fetched at most once
    a day, for ten days; WorldTides costs credits, so its two weeks are kept
    for days. Predictions from an earlier day are used while they still
    cover the coming week. `failing` says since when a source has failed, by
    "tide:<key>" or "current:<id>", and is saved, so a reload doesn't start
    it again. `key_problem` says why WorldTides can't be asked: "missing",
    or the error it gave for the key, which is tried again after a while.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        budget: Budget,
    ) -> None:
        """Set up predictions."""
        super().__init__(hass, entry, profiles, "predictions", PREDICTION_INTERVAL)
        self.budget = budget
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._fetched: dict[str, datetime] = {}
        self._loaded = False
        self.failing = self.saved.failing.setdefault("predictions", {})
        self.key_problem: str | None = None
        self._refused: datetime | None = None

    async def _async_update_data(self) -> Predictions:
        if not self._loaded:
            await self._async_load()
        spots = self.profiles.spots.values()
        tide_keys = {key for spot in spots if (key := tide_sources.key(spot))}
        current_stations = {
            spot.current_station
            for spot in spots
            if spot.current_station and spot.current_station != CURRENT_MODEL
        }
        old = self.data or Predictions()
        tides = {k: v for k, v in old.tides.items() if k in tide_keys}
        currents = {k: v for k, v in old.currents.items() if k in current_stations}
        now = dt_util.utcnow()
        # Start a day early, so the timeline can begin at local midnight.
        begin = datetime.combine(now.date() - timedelta(days=1), time(), UTC)
        wanted = {f"tide:{key}" for key in tide_keys} | {
            f"current:{station}" for station in current_stations
        }
        self._fetched = {k: v for k, v in self._fetched.items() if k in wanted}
        before = dict(self.failing)
        for key in self.failing.keys() - wanted:
            del self.failing[key]
        if not any(
            tide_sources.provider(key) == tide_sources.WORLDTIDES for key in tide_keys
        ):
            self.key_problem = self._refused = None
        due: list[tuple[str, Callable[[], Awaitable[Tides | Currents]]]] = [
            (f"tide:{key}", partial(self._async_fetch_tides, key, begin))
            for key in sorted(tide_keys)
            if tide_sources.stale(tides.get(key), self._fetched.get(f"tide:{key}"), now)
        ]
        due += [
            (
                f"current:{station}",
                partial(
                    noaa_coops.async_get_currents, self.session, station, begin.date()
                ),
            )
            for station in sorted(current_stations)
            if not (
                (fetched := self._fetched.get(f"current:{station}"))
                and fetched.date() == now.date()
            )
        ]
        failures: list[str] = []
        for name, fetch in due:
            found = await self._async_get(name, fetch, now)
            key = name.partition(":")[2]
            if isinstance(found, str):
                failures.append(found)
            elif isinstance(found, Tides):
                tides[key] = found
            else:
                currents[key] = found
        if self.failing != before:
            self.saved.async_changed()
        predictions = Predictions(tides, currents)
        if predictions != self.data:
            await self._store.async_save(_to_store(predictions, self._fetched))
        if failures and len(failures) == len(tide_keys) + len(current_stations):
            raise UpdateFailed(f"Couldn't get predictions: {failures[0]}")
        return predictions

    async def _async_get[T](
        self, name: str, fetch: Callable[[], Awaitable[T]], now: datetime
    ) -> T | str:
        """Fetch one source's predictions, or return why it failed.

        Whatever goes wrong with one source, the others are still asked. A
        WorldTides key problem has a repair issue of its own, so it doesn't
        count as the source failing.
        """
        try:
            found = await fetch()
        except Exception as err:
            if not isinstance(err, ProviderError):
                LOGGER.warning("Unexpected error getting %s: %r", name, err)
            kind, _, key = name.partition(":")
            if (
                kind == "tide"
                and self.key_problem
                and tide_sources.provider(key) == tide_sources.WORLDTIDES
            ):
                self.failing.pop(name, None)
            else:
                self.failing.setdefault(name, now)
            return str(err) or type(err).__name__
        self._fetched[name] = now
        self.failing.pop(name, None)
        return found

    async def _async_fetch_tides(self, key: str, begin: datetime) -> Tides:
        """Fetch one source's tides, minding WorldTides' key and the budget."""
        name = tide_sources.provider(key)
        if name == tide_sources.WORLDTIDES:
            api_key = self.entry.options.get(CONF_WORLDTIDES_KEY)
            if not api_key:
                self.key_problem = "missing"
                raise tide_sources.MissingKeyError("No WorldTides key is set")
            if self._refused and dt_util.utcnow() - self._refused < KEY_RETRY:
                # Asking again at once with a refused key wouldn't help.
                raise ProviderError(f"WorldTides refused the key: {self.key_problem}")
            try:
                found = await tide_sources.async_fetch(
                    self.session, key, begin, worldtides_key=api_key
                )
            except worldtides.KeyRejectedError as err:
                self.key_problem, self._refused = str(err), dt_util.utcnow()
                raise
            self.key_problem = self._refused = None
            return found
        if name == tide_sources.MODEL:
            self.budget.add(open_meteo.sea_level_calls(1))
        return await tide_sources.async_fetch(self.session, key, begin)

    async def _async_load(self) -> None:
        """Read the predictions kept from earlier days."""
        self._loaded = True
        stored = await self._store.async_load()
        if not stored:
            return
        try:
            predictions, self._fetched = _from_store(stored)
        except AttributeError, KeyError, TypeError, ValueError:
            LOGGER.warning("Ignoring unreadable saved tide predictions")
            return
        self.data = predictions


async def async_remove_predictions(hass: HomeAssistant) -> None:
    """Delete the saved predictions, when SailCast is deleted."""
    store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
    await store.async_remove()


class AlertCoordinator(SourceCoordinator[tuple[Alert, ...]]):
    """Official warnings for every spot.

    NWS zones are fetched in one request, and each pin, Canadian area or
    European country in one of its own. When one source fails, the warnings
    it last gave stay until they end, so a failure never makes a warning
    disappear, even across a restart: the warnings are saved with the source
    that gave each, a MeteoAlarm country or "" for the others. A warning
    that counts for a while after it ends, as a Special Marine Warning does
    for 30 minutes, stays that long though its source no longer lists it. `places`
    holds the MeteoAlarm regions near each pin, and `details` each MeteoAlarm
    warning's text by country, read once.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, profiles: Profiles
    ) -> None:
        """Set up warnings."""
        super().__init__(hass, entry, profiles, "warnings", ALERT_INTERVAL)
        self.places: dict[str, meteoalarm.Place] = {}
        self.details: dict[str, dict[str, meteoalarm.Details]] = {}
        self._sources: dict[Alert, str] = {}
        self._restored = False
        self._placing: asyncio.Task[None] | None = None
        self._waited_out = False
        # When MeteoAlarm's regions last failed with a warning in the log,
        # and how long until the next; that follows the download's back-off.
        self._regions_warned: datetime | None = None
        self._regions_gap = FIRST_RETRY

    async def _async_update_data(self) -> tuple[Alert, ...]:
        keys = {
            key
            for spot in self.profiles.spots.values()
            if (key := alert_sources.key(spot))
        }
        if not keys:
            return ()
        now = dt_util.utcnow()
        if not self._restored and (
            saved := {
                alert: source
                for source, alert in self.saved.warnings
                if warning_until(alert.event, alert.end) > now
                and any(alert_sources.applies(alert, key) for key in keys)
            }
        ):
            # The warnings saved before a reload or restart, until they end.
            self._sources, self.data = saved, tuple(saved)
        self._restored = True
        if new := sorted(
            key
            for key in keys
            if alert_sources.provider(key) == alert_sources.METEOALARM
            and key not in self.places
        ):
            await self._async_wait_for_places(new)
        found, failed = await self._async_fetch(keys)
        if len(failed) == len(keys):
            message = next(text for why in failed.values() for text in why.values())
            raise UpdateFailed(f"Couldn't get warnings: {message}")
        # A warning that comes in again, perhaps changed, replaces the one
        # kept; one its own source answered without is gone, unless it has
        # ended and still counts for a while after. A key whose MeteoAlarm
        # regions couldn't be read fails under "", for all its countries.
        fresh = {_identity(alert) for _, alert in found}
        kept = []
        for alert in self.data or ():
            if (
                warning_until(alert.event, alert.end) <= now
                or _identity(alert) in fresh
            ):
                continue
            source = self._sources.get(alert)
            if alert.end <= now or any(
                alert_sources.applies(alert, key)
                and (source is None or source in sources or "" in sources)
                for key, sources in failed.items()
            ):
                kept.append((source or "", alert))
        found += kept
        self._sources = {alert: source for source, alert in found}
        if tuple(found) != self.saved.warnings:
            self.saved.warnings = tuple(found)
            self.saved.async_changed()
        return tuple(alert for _, alert in found)

    async def _async_fetch(
        self, keys: set[str]
    ) -> tuple[list[tuple[str, Alert]], dict[str, dict[str, str]]]:
        """Return each source's warnings, and why each failing key's sources failed.

        Each MeteoAlarm country is asked on its own, so every warning is
        known by the source that gave it. Failures are by key, then source.
        """
        zone = dt_util.get_default_time_zone()
        groups: dict[str, list[str]] = {}
        for key in sorted(keys):
            place = self.places.get(key)
            if alert_sources.provider(key) != alert_sources.METEOALARM or not (
                place and place.countries
            ):
                groups.setdefault("", []).append(key)
                continue
            for country in place.countries:
                groups.setdefault(country, []).append(key)
        for country in self.details.keys() - groups.keys():
            del self.details[country]
        found: list[tuple[str, Alert]] = []
        failed: dict[str, dict[str, str]] = {}
        for source, group in sorted(groups.items()):
            places = (
                {
                    key: meteoalarm.Place(self.places[key].regions, (source,))
                    for key in group
                }
                if source
                else self.places
            )
            fetched = await alert_sources.async_fetch(
                self.session, group, zone, places, self.details.setdefault(source, {})
            )
            found += [(source, alert) for alert in fetched.alerts]
            for key, message in fetched.failed.items():
                failed.setdefault(key, {})[source] = message
        return found, failed

    async def _async_wait_for_places(self, keys: list[str]) -> None:
        """Find new pins' MeteoAlarm regions, waiting a few seconds at most.

        The regions kept on disk are read at once, but the first download
        can take minutes. It goes on in the background, so setup and the
        other spots' warnings don't wait for it. Until it's done those pins'
        warnings count as failed, and they're asked for again then.
        """
        if self._placing is None or self._placing.done():
            self._placing = self.entry.async_create_background_task(
                self.hass, self._async_place(keys), "sailcast meteoalarm regions"
            )
        try:
            async with asyncio.timeout(REGIONS_WAIT):
                await asyncio.shield(self._placing)
        except TimeoutError:
            self._waited_out = True

    async def _async_place(self, keys: list[str]) -> None:
        """Find each pin's MeteoAlarm regions, then update if nothing waited.

        While the regions can't be downloaded, the warning in the log comes
        once each time the download is tried again, not with every update.
        """
        regions = self.hass.data.setdefault(DATA_REGIONS, Regions(self.hass))
        for key in keys:
            try:
                self.places[key] = await regions.async_place(*alert_sources.pin(key))
            except ProviderError as err:
                now = dt_util.utcnow()
                warned = self._regions_warned
                if warned is None or now - warned >= self._regions_gap:
                    LOGGER.warning("Couldn't get MeteoAlarm's regions: %s", err)
                    if warned is not None:
                        self._regions_gap = min(self._regions_gap * 2, RETRY_AFTER)
                    self._regions_warned = now
                else:
                    LOGGER.debug("Couldn't get MeteoAlarm's regions: %s", err)
            else:
                self._regions_warned, self._regions_gap = None, FIRST_RETRY
        if self._waited_out:
            self._waited_out = False
            await self.async_request_refresh()


class TextCoordinator(SourceCoordinator[dict[str, MarineText | None]]):
    """The forecaster's written marine forecast for each NWS zone and Canadian area.

    One request each, hourly. Where one fails, the forecast it last gave is
    kept; a spot's conditions leave it out once it's more than a day old. A
    zone with no written forecast, such as an open lake's, is kept as None.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, profiles: Profiles
    ) -> None:
        """Set up the written forecasts."""
        super().__init__(hass, entry, profiles, "written forecasts", TEXT_INTERVAL)

    async def _async_update_data(self) -> dict[str, MarineText | None]:
        keys = sorted(
            {
                kept
                for spot in self.profiles.spots.values()
                if (kept := alert_sources.text_key(spot))
            }
        )
        old = self.data or {}
        found: dict[str, MarineText | None] = {}
        failures: list[str] = []
        for kept in keys:
            try:
                found[kept] = await alert_sources.async_fetch_text(self.session, kept)
            except ProviderError as err:
                failures.append(str(err))
                found[kept] = old.get(kept)
        if failures and len(failures) == len(keys):
            raise UpdateFailed(f"Couldn't get the written forecast: {failures[0]}")
        return found


@dataclass(frozen=True, slots=True)
class WindSource:
    """Where a spot's wind readings for its accuracy come from."""

    kind: str
    station: str | None
    point: tuple[float, float]
    sea: bool


def wind_sources(spot: Spot) -> list[WindSource]:
    """Return a spot's sources of wind readings, best first.

    Your sensors are at the spot, so the forecast there is the spot's; a
    buoy's and an airport's is where each is, from the sea or land.
    """
    found = []
    if (wind := spot.reading_sensors.get("wind")) is not None:
        found.append(WindSource(SENSORS, wind, (spot.latitude, spot.longitude), True))
    for kind, station, sea in ((BUOY, spot.buoy, True), (AIRPORT, spot.airport, False)):
        if station and (point := spot.source_points.get(kind)) is not None:
            found.append(WindSource(kind, station, point, sea))
    return found


class AccuracyCoordinator(SourceCoordinator[dict[str, Accuracy]]):
    """How each model did lately at each spot with wind readings, by spot.

    Each spot's is worked out once a day, from its best source of readings
    that has enough, and kept on disk, so a restart doesn't fetch it again.
    It's for the panel only; nothing is rated from it. Your sensors' source
    is the wind sensor's entity ID, which is shown as "your sensors".
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        budget: Budget,
        observations: ObservationCoordinator,
    ) -> None:
        """Set up the accuracy."""
        super().__init__(hass, entry, profiles, "accuracy", ACCURACY_INTERVAL)
        self.budget = budget
        self.observations = observations
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, ACCURACY_KEY)
        self._loaded = False
        # When each spot was last worked out, even without enough readings.
        self._tried: dict[str, datetime] = {}

    async def _async_update_data(self) -> dict[str, Accuracy]:
        if not self._loaded:
            stored = await self._store.async_load() or {}
            self.data = {}
            for spot_id, item in stored.get("spots", {}).items():
                try:
                    self.data[spot_id] = Accuracy.from_dict(item)
                except KeyError, TypeError, ValueError:
                    continue
            self._loaded = True
        now = dt_util.utcnow()
        old = self.data or {}
        found: dict[str, Accuracy] = {}
        attempts = failures = 0
        for spot in self.profiles.spots.values():
            sources = wind_sources(spot)
            kept = old.get(spot.id)
            if kept and not any(
                (source.kind, _stored_station(source)) == (kept.kind, kept.station)
                for source in sources
            ):
                # From a source the spot no longer has.
                kept = None
            if kept:
                found[spot.id] = kept
            tried = max(
                (
                    when
                    for when in (kept and kept.made, self._tried.get(spot.id))
                    if when
                ),
                default=None,
            )
            if not sources or (tried and now - tried < ACCURACY_EVERY):
                continue
            attempts += 1
            try:
                accuracy = await self._async_spot(sources, now)
            except ProviderError as err:
                failures += 1
                LOGGER.debug("Couldn't work out %s's accuracy: %s", spot.name, err)
                continue
            self._tried[spot.id] = now
            if accuracy is not None:
                found[spot.id] = accuracy
        if found != old:
            await self._store.async_save(
                {"spots": {key: item.as_dict() for key, item in found.items()}}
            )
        if attempts and failures == attempts:
            raise UpdateFailed("Couldn't work out how the models did")
        return found

    async def _async_spot(
        self, sources: list[WindSource], now: datetime
    ) -> Accuracy | None:
        """Return how the models did against the first source with enough readings."""
        start = now - timedelta(days=open_meteo.PREVIOUS_DAYS)
        failed: ProviderError | None = None
        for source in sources:
            try:
                measured = await self._async_measured(source, start, now)
            except ProviderError as err:
                # The next source may still have readings; try this one again soon.
                failed = failed or err
                continue
            if not measured:
                continue
            forecast = await open_meteo.async_get_previous(
                self.session, source.point, sea=source.sea
            )
            self.budget.add(open_meteo.previous_calls(1))
            if accuracy := compare(
                forecast,
                measured,
                kind=source.kind,
                station=_stored_station(source),
                now=now,
            ):
                return accuracy
        if failed:
            raise failed
        return None

    async def _async_measured(
        self, source: WindSource, start: datetime, now: datetime
    ) -> dict[datetime, float]:
        """Return the wind measured at a source each hour, at 10 m where known."""
        if source.kind == SENSORS:
            return await ha_entity.async_hourly_wind(
                self.hass, source.station or "", start, now
            )
        readings: tuple[Reading, ...]
        if source.kind == BUOY:
            text = await ndbc.async_get_whole_file(self.session, source.station or "")
            readings = await self.hass.async_add_executor_job(
                ndbc.parse_wind_history, text
            )
            height = await self.observations.async_height(source.station or "")
            readings = ndbc.at_standard_height(
                Readings(history={"wind": readings}), height
            ).history.get("wind", ())
        else:
            readings = await metar.async_get_wind_history(
                self.session,
                source.station or "",
                open_meteo.PREVIOUS_DAYS * 24,
            )
        return hourly([reading for reading in readings if reading.time >= start])


async def async_remove_accuracy(hass: HomeAssistant) -> None:
    """Delete the saved accuracy, when SailCast is deleted."""
    store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, ACCURACY_KEY)
    await store.async_remove()


def _identity(alert: Alert) -> tuple[str, str, datetime]:
    """Return what makes a warning the same one when it's sent again, changed."""
    return alert.zone, alert.event, alert.start


def _alert_data(alert: Alert) -> dict[str, Any]:
    """Return a warning as JSON-ready data."""
    return {
        item.name: value.isoformat() if isinstance(value, datetime) else value
        for item in fields(Alert)
        if (value := getattr(alert, item.name)) is not None
    }


def _alert(data: dict[str, Any]) -> Alert:
    """Read a saved warning."""

    def when(key: str) -> datetime | None:
        value = data.get(key)
        return None if value is None else _aware(datetime.fromisoformat(value))

    def words(key: str) -> str | None:
        value = data.get(key)
        return None if value is None else str(value)

    start, end = when("start"), when("end")
    if start is None or end is None:
        raise ValueError("A saved warning has no start or end")
    return Alert(
        event=str(data["event"]),
        zone=str(data["zone"]),
        start=start,
        end=end,
        headline=words("headline"),
        issued=when("issued"),
        issuer=words("issuer"),
        details=words("details"),
    )


class ResultsCoordinator(DataUpdateCoordinator[Results]):
    """Ratings, scores and windows, worked out again when a source changes.

    The hours sailors set for single dates come from the store, and each
    spot's lightning strike from `strikes`. Until the first results are
    worked out there are none, and the entities are unavailable. A refresh
    asked for while the results are being worked out comes once they're
    done, so a change that came in meanwhile isn't lost.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        sources: Sources,
        store: SailCastStore,
        *,
        strikes: Strikes,
    ) -> None:
        """Set up the results."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name="SailCast results",
            request_refresh_debouncer=Debouncer(
                hass, LOGGER, cooldown=1.0, immediate=True
            ),
        )
        self.entry = entry
        self.profiles = profiles
        self.sources = sources
        self.store = store
        self.strikes = strikes
        self.data = Results()
        # Calendar text in Home Assistant's language, read again each time.
        self.wording: Wording | None = None
        # Whether the results are being worked out, and asked for again.
        self._working = False
        self._again = False

    @callback
    def async_follow_sources(self) -> list[CALLBACK_TYPE]:
        """Refresh whenever a source changes, and return the unsubscribers."""
        return [
            source.async_add_listener(self._async_source_changed)
            for source in self.sources.all
        ]

    @callback
    def _async_source_changed(self) -> None:
        self.entry.async_create_background_task(
            self.hass, self.async_request_refresh(), "sailcast results"
        )

    @callback
    def async_new_hour(self, now: datetime) -> None:
        """Move "now" on to the next hour."""
        self._async_source_changed()

    @callback
    def async_refresh_soon(self) -> None:
        """Work the results out again soon, such as after a lightning strike."""
        self._async_source_changed()

    async def async_request_refresh(self) -> None:
        """Refresh soon, or once the results being worked out are done."""
        if self._working:
            self._again = True
            return
        await super().async_request_refresh()

    async def _async_update_data(self) -> Results:
        self._working = True
        try:
            return await self._async_work_out()
        finally:
            self._working = False
            if self._again:
                self._again = False
                self._async_source_changed()

    async def _async_work_out(self) -> Results:
        """Read the sensors, strikes and set hours, then work the results out.

        The work moves to a worker thread once they're read.
        """
        self.wording = await Wording.async_load(self.hass)
        zone = dt_util.get_default_time_zone()
        now = dt_util.utcnow()
        # Sensors are read here, in the event loop, before the work moves to
        # a worker thread.
        spots = self.profiles.spots.values()
        sensors = {
            spot.id: ha_entity.read(self.hass, spot.reading_sensors)
            for spot in spots
            if spot.reading_sensors
        }
        strikes = {
            spot.id: strike
            for spot in spots
            if (strike := self.strikes.get(spot.id, now)) is not None
        }
        hours = {sailor: self.store.hours(sailor) for sailor in self.profiles.sailors}
        return await self.hass.async_add_executor_job(
            self._compute, zone, now, sensors, strikes, hours
        )

    def _compute(
        self,
        zone: tzinfo,
        now: datetime,
        sensors: dict[str, Readings],
        strikes: dict[str, Strike],
        hours: dict[str, dict[date, DayHours | None]],
    ) -> Results:
        """Build each spot's timeline and every outlook, in a worker thread."""
        today = now.astimezone(zone).date()
        conditions = {
            spot.id: spot_conditions
            for spot in self.profiles.spots.values()
            if (
                spot_conditions := self.sources.conditions(
                    spot,
                    today,
                    zone,
                    now,
                    sensors=sensors.get(spot.id),
                    strike=strikes.get(spot.id),
                )
            )
        }
        return compute(self.profiles, conditions, hours)


def _stored_station(source: WindSource) -> str | None:
    """Return a source's station as an accuracy keeps it: none for sensors."""
    return None if source.kind == SENSORS else source.station


@dataclass
class Sources:
    """The source coordinators, and each pin's shoreline."""

    forecast: ForecastCoordinator
    marine: MarineCoordinator
    predictions: PredictionCoordinator
    alerts: AlertCoordinator
    spread: SpreadCoordinator
    observations: ObservationCoordinator
    texts: TextCoordinator
    accuracy: AccuracyCoordinator
    shorelines: Shorelines

    @property
    def all(self) -> tuple[SourceCoordinator[Any], ...]:
        """Return every source."""
        return (
            self.forecast,
            self.marine,
            self.predictions,
            self.alerts,
            self.spread,
            self.observations,
            self.texts,
        )

    def shoreline(self, spot: Spot) -> Shoreline | None:
        """Return a spot's shoreline, if its pin has been measured."""
        return self.shorelines.get(spot.latitude, spot.longitude)

    def readings(
        self, spot: Spot, sensors: Readings | None = None
    ) -> tuple[Observation, ...]:
        """Return a spot's sources of readings: its sensors, buoy and airport."""
        observed = self.observations.data or Observed()
        found = []
        if spot.reading_sensors:
            found.append(Observation(SENSORS, None, sensors or Readings()))
        for kind, station in ((BUOY, spot.buoy), (AIRPORT, spot.airport)):
            key = f"{kind}:{station}"
            if station and key in observed.readings:
                found.append(
                    Observation(
                        kind,
                        station,
                        observed.readings[key],
                        observed.forecasts.get(key),
                        observed.marine.get(key),
                    )
                )
        return tuple(found)

    def conditions(
        self,
        spot: Spot,
        today: date,
        zone: tzinfo,
        now: datetime,
        *,
        sensors: Readings | None = None,
        strike: Strike | None = None,
    ) -> SpotConditions | None:
        """Return a spot's timeline for the coming week, if it has a forecast.

        `strike` is the spot's latest close lightning strike, while it counts.
        """
        forecast = (self.forecast.data or {}).get(spot.id)
        if forecast is None:
            return None
        predictions = self.predictions.data or Predictions()
        tides = predictions.tides.get(tide_sources.key(spot) or "")
        currents = predictions.currents.get(spot.current_station or "")
        warnings = alert_sources.key(spot)
        alerts = tuple(
            alert
            for alert in self.alerts.data or ()
            if warnings and alert_sources.applies(alert, warnings)
        )
        days = [
            daylight(spot.latitude, spot.longitude, today + timedelta(days=n), zone)
            for n in range(DAYS)
        ]
        marine = (self.marine.data or {}).get(spot.id)
        hours = build(
            forecast=forecast,
            days=days,
            marine=marine,
            tides=tides,
            currents=currents,
            model_currents=spot.current_station == CURRENT_MODEL,
            alerts=alerts,
            spread=(self.spread.data or {}).get(spot.id),
        )
        shoreline = self.shoreline(spot)
        measured = shoreline if shoreline and shoreline.on_water else None
        observations = self.readings(spot, sensors)
        text = (self.texts.data or {}).get(alert_sources.text_key(spot) or "")
        if text and now - text.issued >= TEXT_KEPT:
            text = None
        hours, adjustments = localize(
            hours,
            now=now,
            forecast=forecast,
            marine=marine,
            observations=observations,
            open_water=spot.open_water,
            exposed=spot.exposed or (measured.exposed if measured else None),
            fetch=_fetch(spot, measured),
            strike=strike,
        )
        return SpotConditions(
            spot=spot,
            hours=tuple(hours),
            days=tuple(days),
            tides=tides,
            # The ocean model's highs and lows are too rough to give times for.
            tide_events=tides.events if tides and not _rough(tides) else (),
            current_events=currents.events if currents else (),
            alerts=alerts,
            observations=observations,
            adjustments=adjustments,
            shoreline=shoreline,
            marine_text=text,
        )


def _rough(tides: Tides) -> bool:
    """Return whether tides are the ocean model's rough curve."""
    return tide_sources.provider(tides.station) == tide_sources.MODEL


def _fetch(spot: Spot, shoreline: Shoreline | None) -> Callable[[float], float] | None:
    """Return the open water upwind of a direction: set by hand, or measured."""
    if (by_hand := spot.fetch) is not None:
        return lambda _direction: by_hand
    return shoreline.fetch if shoreline else None


@dataclass
class SailCastData:
    """Everything SailCast keeps while its entry is loaded."""

    profiles: Profiles
    budget: Budget
    sources: Sources
    results: ResultsCoordinator
    planner: Planner
    watch: WindowWatch
    briefings: Briefings
    saved: Saved

    @classmethod
    def create(
        cls,
        hass: HomeAssistant,
        entry: ConfigEntry,
        profiles: Profiles,
        store: SailCastStore,
    ) -> SailCastData:
        """Create the coordinators and planner for an entry.

        What's saved about the sources is read first, with `Saved.async_load`.
        """
        saved = get_saved(hass)
        budget = saved.budget
        observations = ObservationCoordinator(hass, entry, profiles, budget)
        sources = Sources(
            forecast=ForecastCoordinator(hass, entry, profiles, budget),
            marine=MarineCoordinator(hass, entry, profiles, budget),
            predictions=PredictionCoordinator(hass, entry, profiles, budget),
            alerts=AlertCoordinator(hass, entry, profiles),
            spread=SpreadCoordinator(hass, entry, profiles, budget),
            observations=observations,
            texts=TextCoordinator(hass, entry, profiles),
            accuracy=AccuracyCoordinator(hass, entry, profiles, budget, observations),
            shorelines=hass.data.setdefault(DATA_SHORELINES, Shorelines(hass)),
        )
        results = ResultsCoordinator(
            hass, entry, profiles, sources, store, strikes=saved.strikes
        )
        return cls(
            profiles=profiles,
            budget=budget,
            sources=sources,
            results=results,
            planner=Planner(hass, store, profiles, results),
            watch=WindowWatch(hass),
            briefings=hass.data.setdefault(DATA_BRIEFINGS, Briefings(hass)),
            saved=saved,
        )


type SailCastConfigEntry = ConfigEntry[SailCastData]


def _to_store(predictions: Predictions, fetched: dict[str, datetime]) -> dict[str, Any]:
    return {
        "fetched": {key: when.isoformat() for key, when in fetched.items()},
        "tides": {
            station: {
                "events": [
                    [event.time.isoformat(), event.height, event.high]
                    for event in tides.events
                ],
                "hourly": [[when.isoformat(), height] for when, height in tides.hourly],
                "datum": tides.datum,
                "name": tides.name,
                "notice": tides.notice,
            }
            for station, tides in predictions.tides.items()
        },
        "currents": {
            station: {
                "flood": currents.flood_direction,
                "ebb": currents.ebb_direction,
                "events": [
                    [event.time.isoformat(), event.speed] for event in currents.events
                ],
            }
            for station, currents in predictions.currents.items()
        },
    }


def _from_store(stored: dict[str, Any]) -> tuple[Predictions, dict[str, datetime]]:
    tides = {
        station: Tides(
            station=station,
            events=tuple(
                TideEvent(datetime.fromisoformat(when), height, high)
                for when, height, high in data["events"]
            ),
            hourly=tuple(
                (datetime.fromisoformat(when), height)
                for when, height in data["hourly"]
            ),
            datum=data.get("datum", "MLLW"),
            name=data.get("name"),
            notice=data.get("notice"),
        )
        for station, data in stored["tides"].items()
    }
    currents = {
        station: Currents(
            station=station,
            events=tuple(
                CurrentEvent(datetime.fromisoformat(when), speed)
                for when, speed in data["events"]
            ),
            flood_direction=data["flood"],
            ebb_direction=data["ebb"],
        )
        for station, data in stored["currents"].items()
    }
    return Predictions(tides, currents), {
        key: _aware(datetime.fromisoformat(when))
        for key, when in stored["fetched"].items()
    }


def _aware(when: datetime) -> datetime:
    """Return a time in UTC; days saved by earlier versions start at midnight."""
    return when if when.tzinfo else when.replace(tzinfo=UTC)
