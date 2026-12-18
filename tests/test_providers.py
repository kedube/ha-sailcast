"""Tests for the data providers, against recorded responses."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
import math
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.sailcast.geo import distance_to_area_km
from custom_components.sailcast.providers import (
    ProviderError,
    fetch_bytes,
    fetch_json,
    metar,
    ndbc,
    noaa_coops,
    nws,
    open_meteo,
)

from .conftest import BAY_POINT, FIXTURES, HARBOR_POINT, fixture, mock_suggestions

BEGIN = date(2026, 11, 2)


def test_forecast() -> None:
    """Each place gets every variable from the three global models, and wind from GEM.

    The recording was made before GEM joined, so its wind is missing.
    """
    forecasts = open_meteo.parse_forecast(fixture("open_meteo_forecast"), 3)
    assert len(forecasts) == 3
    harbor = forecasts[0]
    assert len(harbor.times) == 192
    assert harbor.times[0] == datetime(2026, 11, 1, tzinfo=UTC)
    assert len(harbor.at("wind_speed_10m", 50)) == 4
    assert all(value is not None for value in harbor.at("wind_speed_10m", 50)[:3])
    assert harbor.at("wind_speed_10m", 50)[3] is None
    assert len(harbor.at("wind_gusts_10m", 50)) == 3
    # ICON has no visibility here.
    assert set(harbor.values["visibility"][2]) == {None}


def test_forecast_needs_every_place() -> None:
    """A response for fewer places than asked for is an error."""
    with pytest.raises(ProviderError):
        open_meteo.parse_forecast(fixture("open_meteo_forecast"), 4)


def test_marine() -> None:
    """Marine data comes for the open water spots."""
    marine = open_meteo.parse_marine(fixture("open_meteo_marine"), 2)
    assert [len(place.times) for place in marine] == [192, 192]
    assert marine[0].values["wave_height"][40] is not None


async def test_marine_currents_in_knots(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The ocean model's currents come with the waves, in knots, flowing toward."""
    aioclient_mock.get(
        open_meteo.MARINE_URL,
        params={
            "hourly": ",".join(open_meteo.MARINE_VARIABLES),
            "wind_speed_unit": "kn",
            "cell_selection": "sea",
        },
        json={
            "hourly": {
                "time": [1_793_620_800, 1_793_624_400],
                "wave_height": [0.4, 0.5],
                "ocean_current_velocity": [1.2, None],
                "ocean_current_direction": [92, 288],
            }
        },
    )
    (marine,) = await open_meteo.async_get_marine(
        async_get_clientsession(hass), [BAY_POINT]
    )
    assert marine.values["ocean_current_velocity"] == (1.2, None)
    assert marine.values["ocean_current_direction"] == (92, 288)
    # Six variables still count as one call a place.
    assert open_meteo.marine_calls(1) == 1


def test_open_meteo_calls() -> None:
    """Calls are counted the way Open-Meteo counts them."""
    # 8 variables from 4 models over 9 days: 3.2 calls a place.
    assert open_meteo.forecast_calls(3) == pytest.approx(9.6)
    assert open_meteo.marine_calls(2) == 2


async def test_harmonic_tide_station(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A harmonic station has highs, lows and hourly heights."""
    for interval in ("hilo", "h"):
        aioclient_mock.get(
            noaa_coops.DATA_URL,
            params={"station": "9410170", "interval": interval},
            json=fixture(f"noaa_tides_9410170_{interval}"),
        )
    tides = await noaa_coops.async_get_tides(
        async_get_clientsession(hass), "9410170", BEGIN
    )
    assert len(tides.events) == 38
    assert len(tides.hourly) == 241
    assert tides.events[0].time == datetime(2026, 11, 2, 5, 38, tzinfo=UTC)
    assert not tides.events[0].high
    requested = aioclient_mock.mock_calls[0][1]
    assert requested.query["datum"] == "MLLW"
    assert requested.query["application"] == "SailCast"


async def test_subordinate_tide_station(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A subordinate station has only highs and lows."""
    for interval in ("hilo", "h"):
        aioclient_mock.get(
            noaa_coops.DATA_URL,
            params={"station": "9410166", "interval": interval},
            json=fixture(f"noaa_tides_9410166_{interval}"),
        )
    tides = await noaa_coops.async_get_tides(
        async_get_clientsession(hass), "9410166", BEGIN
    )
    assert len(tides.events) == 38
    assert tides.hourly == ()


def test_tides_error() -> None:
    """A station without predictions is an error."""
    with pytest.raises(ProviderError, match="9410166"):
        noaa_coops.parse_tide_events(fixture("noaa_tides_9410166_h"), "9410166")
    # An error written as plain text is one too.
    with pytest.raises(ProviderError, match="Too many requests"):
        noaa_coops.parse_tide_events({"error": "Too many requests"}, "9410170")


async def test_empty_hourly_tides(hass: HomeAssistant) -> None:
    """An empty answer for the hourly heights is an error, not a crash."""
    # aiohttp reads an empty body as None, which the test mocker doesn't do.
    answers = AsyncMock(side_effect=[fixture("noaa_tides_9410170_hilo"), None])
    with (
        patch.object(noaa_coops, "fetch_json", answers),
        pytest.raises(ProviderError),
    ):
        await noaa_coops.async_get_tides(
            async_get_clientsession(hass), "9410170", BEGIN
        )


async def test_currents(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Current stations give slack and peak times, and their directions."""
    aioclient_mock.get(
        noaa_coops.DATA_URL,
        params={"station": "PCT0056", "bin": "1", "interval": "MAX_SLACK"},
        json=fixture("noaa_currents_PCT0056_1"),
    )
    currents = await noaa_coops.async_get_currents(
        async_get_clientsession(hass), "PCT0056_1", BEGIN
    )
    assert currents.station == "PCT0056_1"
    assert (currents.flood_direction, currents.ebb_direction) == (62, 245)
    assert len(currents.events) == 77
    assert currents.events[0].speed < 0  # an ebb
    assert currents.events[1].speed == 0  # slack


async def test_station_lists(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Station lists come nearest first, and weak currents are left out."""
    aioclient_mock.get(
        f"{noaa_coops.STATIONS_URL}/tidepredstations.json",
        json=fixture("noaa_tide_stations"),
    )
    aioclient_mock.get(
        f"{noaa_coops.STATIONS_URL}/stations.json",
        json=fixture("noaa_current_stations"),
    )
    session = async_get_clientsession(hass)
    tide_stations = await noaa_coops.async_tide_stations_near(
        session, *BAY_POINT, miles=25
    )
    assert [station.id for station in tide_stations[:2]] == ["9410170", "9410152"]
    assert "9410166" in {station.id for station in tide_stations}
    current_stations = await noaa_coops.async_current_stations(session)
    ids = {station.id for station in current_stations}
    assert {"PCT0056_1", "PCT0056_2"} <= ids
    assert "PCT0076_1" not in ids  # weak and variable


def test_alerts() -> None:
    """Alerts run from onset to end, one per zone that's asked for."""
    alerts = nws.parse_alerts(fixture("nws_alerts"), {"PZZ740", "PZZ745"})
    assert len(alerts) == 1
    advisory = alerts[0]
    assert advisory.event == "Small Craft Advisory"
    assert advisory.zone == "PZZ745"
    assert advisory.start == datetime(2026, 11, 3, 21, tzinfo=UTC)
    assert advisory.end == datetime(2026, 11, 4, 12, tzinfo=UTC)
    assert nws.parse_alerts(fixture("nws_alerts"), {"PZZ740"}) == []


def test_alerts_skip_cancellations_and_tests() -> None:
    """Cancelled alerts and test messages don't count."""
    payload = fixture("nws_alerts")
    feature = payload["features"][0]["properties"]
    feature["messageType"] = "Cancel"
    assert nws.parse_alerts(payload, {"PZZ745"}) == []
    feature["messageType"] = "Alert"
    feature["status"] = "Test"
    assert nws.parse_alerts(payload, {"PZZ745"}) == []


async def test_zone_containing_the_spot(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A pin on open water is in its marine zone."""
    mock_suggestions(aioclient_mock)
    zones, covered = await nws.async_marine_zones(
        async_get_clientsession(hass), *HARBOR_POINT
    )
    assert [(zone.id, zone.distance_km) for zone in zones] == [("PZZ740", 0.0)]
    assert covered


async def test_nearest_zone(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A pin in the bay gets the forecast office's zones, nearest first."""
    mock_suggestions(aioclient_mock)
    zones, covered = await nws.async_marine_zones(
        async_get_clientsession(hass), *BAY_POINT
    )
    assert covered
    assert [zone.id for zone in zones] == ["PZZ740", "PZZ745"]
    assert 0 < zones[0].distance_km < 10
    assert zones[1].distance_km > zones[0].distance_km
    # Only the office's own zones are measured.
    measured = [str(call[1]) for call in aioclient_mock.mock_calls]
    assert not any("PZZ6" in url for url in measured)


async def test_no_zones_outside_the_us(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Away from NWS waters there's no zone, and no error."""
    aioclient_mock.get(f"{nws.API}/zones", json={"features": []})
    aioclient_mock.get(f"{nws.API}/points/51.5000,-0.1000", status=404, json={})
    zones = await nws.async_marine_zones(async_get_clientsession(hass), 51.5, -0.1)
    assert zones == ([], False)


def test_empty_zone_outline() -> None:
    """An empty polygon in a zone's outline is nowhere, not an error."""
    square = [[[-117.3, 32.6], [-117.2, 32.6], [-117.2, 32.7], [-117.3, 32.6]]]
    empty = {"type": "Polygon", "coordinates": []}
    assert distance_to_area_km(*BAY_POINT, empty) == math.inf
    found = distance_to_area_km(
        *BAY_POINT, {"type": "MultiPolygon", "coordinates": [[], square]}
    )
    assert found == distance_to_area_km(
        *BAY_POINT, {"type": "Polygon", "coordinates": square}
    )


@pytest.mark.parametrize(
    ("mock", "match"),
    [
        ({"status": 503, "text": "busy"}, "503: busy"),
        ({"text": "not json"}, "invalid|Expecting"),
        ({"exc": TimeoutError()}, "TimeoutError"),
    ],
)
async def test_fetch_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock: dict[str, object],
    match: str,
) -> None:
    """Server errors, bad JSON and timeouts all raise ProviderError."""
    aioclient_mock.get("https://example.com/data", **mock)
    with pytest.raises(ProviderError, match=match):
        await fetch_json(async_get_clientsession(hass), "https://example.com/data")


async def test_requests_name_the_app(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Every request sends SailCast's User-Agent."""
    aioclient_mock.get("https://example.com/data", json={})
    await fetch_json(async_get_clientsession(hass), "https://example.com/data")
    headers = aioclient_mock.mock_calls[0][3]
    assert headers["User-Agent"].startswith("SailCast")


def alert_payload(**changes: object) -> dict[str, object]:
    """Return the recorded Small Craft Advisory, with some properties changed."""
    payload = fixture("nws_alerts")
    payload["features"] = payload["features"][:1]
    payload["features"][0]["properties"].update(changes)
    return payload


def test_alerts_until_further_notice() -> None:
    """An alert with no end runs to the end of the next local day."""
    pacific = ZoneInfo("America/Los_Angeles")
    (alert,) = nws.parse_alerts(
        alert_payload(
            onset="2026-11-03T13:00:00-08:00",
            expires="2026-11-03T19:00:00-08:00",
            ends=None,
        ),
        {"PZZ745"},
        local=pacific,
    )
    assert alert.start == datetime(2026, 11, 3, 21, tzinfo=UTC)
    assert alert.end == datetime(2026, 11, 5, tzinfo=pacific)
    # Its message expiring before its onset still leaves it counting.
    (alert,) = nws.parse_alerts(
        alert_payload(
            onset="2026-11-04T09:00:00-08:00",
            expires="2026-11-03T16:00:00-08:00",
            ends=None,
        ),
        {"PZZ745"},
        local=pacific,
    )
    assert alert.start < alert.end == datetime(2026, 11, 6, tzinfo=pacific)
    # So does an end before the start.
    (alert,) = nws.parse_alerts(
        alert_payload(
            onset="2026-11-04T09:00:00-08:00", ends="2026-11-04T08:00:00-08:00"
        ),
        {"PZZ745"},
        local=pacific,
    )
    assert alert.start < alert.end


def test_alerts_need_offsets() -> None:
    """A time that doesn't say its offset from UTC can't be placed."""
    with pytest.raises(ProviderError, match="offset"):
        nws.parse_alerts(alert_payload(onset="2026-11-03T13:00:00"), {"PZZ745"})
    with pytest.raises(ProviderError):
        nws.parse_alerts({"features": ["odd"]}, {"PZZ745"})
    with pytest.raises(ProviderError):
        nws.parse_alerts(None, {"PZZ745"})


@pytest.mark.parametrize("payload", [None, [], {"hourly": {}}, {"hourly": []}])
def test_forecast_unreadable(payload: object) -> None:
    """An answer without hours is an error, not a crash."""
    with pytest.raises(ProviderError):
        open_meteo.parse_forecast(payload, 1)


def test_forecast_odd_values() -> None:
    """Text in a series is an error; NaN and infinity are missing values."""
    hours = {"time": [1793577600, 1793581200]}
    with pytest.raises(ProviderError):
        open_meteo.parse_marine({"hourly": hours | {"wave_height": ["x", 1]}}, 1)
    with pytest.raises(ProviderError):
        open_meteo.parse_marine({"hourly": {"time": ["soon", 1]}}, 1)
    with pytest.raises(ProviderError):
        open_meteo.parse_marine({"hourly": {"time": [1e30, 1]}}, 1)
    (marine,) = open_meteo.parse_marine(
        {"hourly": hours | {"wave_height": [math.nan, math.inf]}}, 1
    )
    assert marine.values["wave_height"] == (None, None)


def test_forecast_covers_the_last_local_day() -> None:
    """The week's seventh local day is whole even far west of UTC."""
    params = open_meteo._params([(21.3, -157.9)], ("wind_speed_10m",))
    days = int(params["past_days"]) + int(params["forecast_days"])
    now = datetime(2026, 11, 3, 23, 30, tzinfo=UTC)
    first = datetime.combine(now.date() - timedelta(days=1), time(), UTC)
    last_hour = first + timedelta(days=days) - timedelta(hours=1)
    for name in ("Pacific/Honolulu", "Pacific/Pago_Pago", "Pacific/Kiritimati"):
        zone = ZoneInfo(name)
        seventh = now.astimezone(zone).date() + timedelta(days=6)
        end = datetime.combine(seventh + timedelta(days=1), time(), zone)
        assert last_hour >= end - timedelta(hours=1), name
    # The cost doesn't change: still under two weeks.
    assert open_meteo.forecast_calls(3) == pytest.approx(9.6)
    assert open_meteo.wind_calls(1) == 1


async def test_empty_and_oversized_answers(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An empty answer is no data; one far too big is an error."""
    session = async_get_clientsession(hass)
    aioclient_mock.get("https://example.com/empty", text="")
    assert await fetch_json(session, "https://example.com/empty") is None
    aioclient_mock.get("https://example.com/big", text="[" + "1," * 600 + "1]")
    with pytest.raises(ProviderError, match="more than"):
        await fetch_json(session, "https://example.com/big", most=1000)
    with pytest.raises(ProviderError, match="more than"):
        await fetch_bytes(session, "https://example.com/big", most=1000)
    # A limit reads the start, for files read in part.
    assert len(await fetch_bytes(session, "https://example.com/big", limit=10)) == 10
    aioclient_mock.get("https://example.com/error", status=500, text="x" * 100_000)
    with pytest.raises(ProviderError) as caught:
        await fetch_json(session, "https://example.com/error")
    assert len(str(caught.value)) < 300


async def test_zones_without_answers(hass: HomeAssistant) -> None:
    """Empty or odd answers about zones are no zones, or an error, not a crash."""
    session = async_get_clientsession(hass)
    answers = AsyncMock(side_effect=[None, None])
    with patch.object(nws, "fetch_json", answers):
        assert await nws.async_marine_zones(session, *BAY_POINT) == ([], True)
    answers = AsyncMock(side_effect=[{"features": [{"properties": []}]}])
    with patch.object(nws, "fetch_json", answers), pytest.raises(ProviderError):
        await nws.async_marine_zones(session, *BAY_POINT)
    answers = AsyncMock(
        side_effect=[{"features": []}, {"properties": {"cwa": "SGX"}}, []]
    )
    with patch.object(nws, "fetch_json", answers), pytest.raises(ProviderError):
        await nws.async_marine_zones(session, *BAY_POINT)


async def test_every_office_zone_is_measured(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An office with many zones still finds the nearest, wherever it's listed."""
    near = fixture("nws_zone_PZZ740")
    far = {
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[-120, 30], [-119, 30], [-119, 31], [-120, 30]]],
        }
    }
    listing = [
        {"properties": {"id": f"PZZ{number}", "name": f"Zone {number}", "cwa": ["SGX"]}}
        for number in range(800, 830)
    ]
    aioclient_mock.get(
        f"{nws.API}/zones",
        params={"point": f"{BAY_POINT[0]:.4f},{BAY_POINT[1]:.4f}"},
        json={"features": []},
    )
    aioclient_mock.get(
        f"{nws.API}/points/{BAY_POINT[0]:.4f},{BAY_POINT[1]:.4f}",
        json=fixture("nws_points_bay"),
    )
    aioclient_mock.get(f"{nws.API}/zones", json={"features": listing})
    for number in range(800, 830):
        aioclient_mock.get(
            f"{nws.API}/zones/coastal/PZZ{number}", json=near if number == 829 else far
        )
    zones, covered = await nws.async_marine_zones(
        async_get_clientsession(hass), *BAY_POINT
    )
    assert covered
    assert len(zones) == 30
    assert zones[0].id == "PZZ829"


def test_noaa_odd_values() -> None:
    """NaN and infinite predictions are missing; an odd list is an error."""
    hourly = {
        "predictions": [
            {"t": "2026-11-02 00:00", "v": "NaN"},
            {"t": "2026-11-02 01:00", "v": "inf"},
            {"t": "2026-11-02 02:00", "v": "0.5"},
        ]
    }
    assert noaa_coops.parse_tide_heights(hourly, "x") == (
        (datetime(2026, 11, 2, 2, tzinfo=UTC), 0.5),
    )
    currents = fixture("noaa_currents_PCT0056_1")
    first = currents["current_predictions"]["cp"][0]
    first["Velocity_Major"] = "nan"
    first["meanFloodDir"] = "nan"
    found = noaa_coops.parse_currents(currents, "PCT0056_1")
    assert len(found.events) == 76
    assert found.flood_direction is None
    with pytest.raises(ProviderError):
        noaa_coops.parse_currents({"current_predictions": {"cp": ["odd"]}}, "x")


async def test_odd_current_station_list(hass: HomeAssistant) -> None:
    """A station list that isn't one is an error, not a crash."""
    answers = AsyncMock(return_value={"stations": ["odd"]})
    with patch.object(noaa_coops, "fetch_json", answers), pytest.raises(ProviderError):
        await noaa_coops.async_current_stations(async_get_clientsession(hass))


def test_buoy_odd_values() -> None:
    """NaN and infinite readings are missing, like "MM"."""
    text = (
        "#YY  MM DD hh mm WDIR WSPD GST\n"
        "#yr  mo dy hr mn degT m/s  m/s\n"
        "2026 11 02 22 26  nan  inf   5\n"
        "2026 11 02 22 16  200    4   6\n"
    )
    readings = ndbc.parse_readings(text)
    assert readings.get("wind_direction").value == 200  # type: ignore[union-attr]
    assert readings.get("wind").value == pytest.approx(4 * 1.943844)  # type: ignore[union-attr]
    assert readings.get("gust").time.minute == 26  # type: ignore[union-attr]


async def test_station_ids_stay_in_their_path(hass: HomeAssistant) -> None:
    """An ID put in an address can't reach another of the service's pages."""
    session = async_get_clientsession(hass)
    answers = AsyncMock(return_value=b"")
    with patch.object(ndbc, "fetch_bytes", answers), pytest.raises(ProviderError):
        await ndbc.async_get_readings(session, "46225/../x")
    assert "46225%2F..%2FX.txt" in answers.call_args.args[1]
    answers = AsyncMock(return_value=b"")
    with patch.object(ndbc, "fetch_bytes", answers):
        await ndbc.async_anemometer_height(session, "a&b=c")
    assert answers.call_args.args[1].endswith("station=A%26B%3DC")


async def test_no_airports_or_reports(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """aviationweather.gov's empty answer for no data is nothing, not a failure."""
    assert metar.parse_airports(None) == []
    assert metar.parse_reports(None) == {}
    aioclient_mock.get(metar.STATIONINFO_URL, status=204, text="")
    aioclient_mock.get(metar.METAR_URL, status=204, text="")
    session = async_get_clientsession(hass)
    assert await metar.async_airports_near(session, 0.0, -140.0, 40) == []
    assert await metar.async_get_reports(session, ["KSAN"]) == {}
    # Odd items are passed over.
    assert metar.parse_airports([{"siteType": 5}, {"siteType": ["METAR"]}]) == []
    assert metar.parse_reports([{"icaoId": ["K"], "obsTime": 1}]) == {}
    nan = metar.parse_reports([{"icaoId": "KAAA", "obsTime": 100, "wspd": math.nan}])
    assert nan["KAAA"].get("wind") is None


async def test_airports_across_the_antimeridian(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A box across the antimeridian is asked for in two halves."""
    east_half, west_half = metar.boxes(-16.8, 179.9, 40)
    for box, airport in (
        (west_half, {"icaoId": "NFNM", "lat": -16.69, "lon": -179.88}),
        (east_half, {"icaoId": "NFNA", "lat": -17.0, "lon": 179.6}),
    ):
        aioclient_mock.get(
            metar.STATIONINFO_URL,
            params={"bbox": box},
            json=[airport | {"site": "An airport", "siteType": ["METAR"]}],
        )
    found = await metar.async_airports_near(
        async_get_clientsession(hass), -16.8, 179.9, 40
    )
    assert {airport.id for airport in found} == {"NFNM", "NFNA"}
    boxes = [call[1].query["bbox"] for call in aioclient_mock.mock_calls]
    assert len(boxes) == 2
    for box in boxes:
        south, west_edge, north, east_edge = (float(part) for part in box.split(","))
        assert -180 <= west_edge < east_edge <= 180
        assert south < -16.8 < north
    assert metar.boxes(-16.8, -179.9, 40)[1].split(",")[3].startswith("-179.5")
    assert len(metar.boxes(89.9, 0, 40)) == 1
    assert metar.boxes(89.9, 0, 40)[0].split(",")[2] == "90.0000"


def test_buoy_average_period() -> None:
    """A buoy's wave period is its average, like the forecast's mean period."""
    readings = ndbc.parse_readings((FIXTURES / "ndbc_46258.txt").read_text())
    # The newest row's dominant period is 15 s, and its average 9.3 s.
    assert readings.get("wave_period").value == 9.3  # type: ignore[union-attr]


async def test_buoy_marine_has_the_wave_period(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The forecast at buoys has the mean wave period, to compare with theirs."""
    aioclient_mock.get(open_meteo.MARINE_URL, json=fixture("open_meteo_marine_buoys"))
    marine = await open_meteo.async_get_buoy_marine(
        async_get_clientsession(hass), [(32.7, -117.5), (32.7, -117.2)]
    )
    requested = aioclient_mock.mock_calls[0][1].query["hourly"].split(",")
    assert "wave_period" in requested
    assert all(
        all(value is not None for value in place.values["wave_period"])
        for place in marine
    )
    assert open_meteo.buoy_calls(2) == 2


def test_zone_forecast() -> None:
    """A marine zone's written forecast, each period on the day it's about."""
    text = nws.parse_zone_forecast(fixture("nws_zone_forecast_PZZ740"))
    assert text is not None
    assert text.provider == "nws"
    assert text.issued == datetime(2026, 11, 2, 21, 30, tzinfo=UTC)
    assert [period.name["en"] for period in text.on(date(2026, 11, 2))] == [
        "This Afternoon",
        "Tonight",
    ]
    tuesday = text.on(date(2026, 11, 3))
    assert [period.name["en"] for period in tuesday] == ["Tue", "Tue Night"]
    assert tuesday[0].text["en"].startswith("Wind ")
    # Spaces are tidied, and the forecast is in English only.
    assert "  " not in tuesday[0].text["en"]
    assert set(tuesday[0].text) == {"en"}
    assert [period.name["en"] for period in text.on(date(2026, 11, 7))] == ["Sat"]
    assert tuesday[0].as_dict() == {
        "name": {"en": "Tue"},
        "text": {"en": tuesday[0].text["en"]},
        "dates": ["2026-11-03"],
    }


@pytest.mark.parametrize(
    ("names", "days"),
    [
        # A holiday's name has no weekday: it's the day after the night before.
        (
            ["Tonight", "Wed", "Wed Night", "Thanksgiving Day", "Thu Night", "Fri"],
            [24, 25, 25, 26, 26, 27],
        ),
        (["Rest Of Today", "Overnight", "Wednesday"], [24, 24, 25]),
        # A forecast written late in the week runs into the next.
        (["Sun", "Sun Night", "Mon"], [29, 29, 30]),
    ],
)
def test_zone_forecast_days(names: list[str], days: list[int]) -> None:
    """Each period's date comes from its name, or follows the one before."""
    payload = {
        "properties": {
            "updated": "2026-11-24T03:00:00-08:00",
            "periods": [
                {"name": name, "detailedForecast": "Wind light."} for name in names
            ],
        }
    }
    text = nws.parse_zone_forecast(payload)
    assert text is not None
    assert [period.dates[0].day for period in text.periods] == days


@pytest.mark.parametrize(
    ("updated", "names", "days"),
    [
        # Written after midnight, tonight ends on the holiday's morning.
        (
            "2026-11-26T00:45:00-08:00",
            ["Rest Of Tonight", "Thanksgiving Day", "Thu Night", "Fri", "Sat"],
            [26, 26, 26, 27, 28],
        ),
        (
            "2026-11-26T03:00:00-08:00",
            ["Overnight", "Thanksgiving Day", "Thu Night", "Fri"],
            [26, 26, 26, 27],
        ),
        # Written the evening before, it's the day after the night.
        (
            "2026-11-25T21:00:00-08:00",
            ["Tonight", "Thanksgiving Day", "Thu Night", "Fri"],
            [25, 26, 26, 27],
        ),
    ],
)
def test_zone_forecast_holiday_after_midnight(
    updated: str, names: list[str], days: list[int]
) -> None:
    """A holiday after tonight's forecast is dated by when tonight ends."""
    payload = {
        "properties": {
            "updated": updated,
            "periods": [
                {"name": name, "detailedForecast": "Wind light."} for name in names
            ],
        }
    }
    text = nws.parse_zone_forecast(payload)
    assert text is not None
    assert [period.dates[0].day for period in text.periods] == days


async def test_zone_without_a_written_forecast(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An open lake zone has no written forecast of its own, which isn't an error."""
    aioclient_mock.get(f"{nws.API}/zones/forecast/LMZ779/forecast", status=404)
    session = async_get_clientsession(hass)
    assert await nws.async_get_zone_forecast(session, "LMZ779") is None
    assert (
        nws.parse_zone_forecast(
            {"properties": {"updated": "2026-11-24T03:00:00-08:00"}}
        )
        is None
    )
    with pytest.raises(ProviderError):
        nws.parse_zone_forecast({"properties": {"periods": []}})
    with pytest.raises(ProviderError):
        nws.parse_zone_forecast([])
