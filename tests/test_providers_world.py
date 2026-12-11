"""Tests for the tide and warning providers outside the US."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
import json
import math
import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.sailcast import alerts, tides
from custom_components.sailcast.limits import WarningGroup, warning_group
from custom_components.sailcast.providers import (
    ProviderError,
    Tides,
    chs,
    eccc,
    kartverket,
    meteoalarm,
    noaa_coops,
    nws,
    open_meteo,
    rws,
    turning_points,
    worldtides,
)

from .conftest import (
    GARDA_POINT,
    SOLENT_POINT,
    VLISSINGEN_POINT,
    WADDEN_POINT,
    WORLD_RECORDED,
    WORLDTIDES_KEY,
    fixture,
    meteoalarm_geocodes,
    text_fixture,
    worldtides_response,
)

BEGIN = datetime(2026, 11, 2, tzinfo=UTC)


def test_turning_points() -> None:
    """Highs and lows fall between the hours, on the curve through them."""
    hourly = [
        (BEGIN + timedelta(hours=h), 1.5 * math.cos(2 * math.pi * (h - 3.3) / 12.42))
        for h in range(30)
    ]
    events = turning_points(hourly)
    assert [event.high for event in events] == [True, False, True, False, True]
    assert abs(events[0].time - (BEGIN + timedelta(hours=3.3))) < timedelta(minutes=3)
    assert events[1].height == pytest.approx(-1.5, abs=0.01)
    # With hours missing around a high, it isn't guessed from either side.
    assert turning_points(hourly[:3] + hourly[6:]) == events[1:]


def test_rijkswaterstaat() -> None:
    """Dutch stations come from the catalogue, and tides in cm above NAP."""
    stations = rws.parse_stations(fixture("rws_catalogue"))
    assert len(stations) > 90
    harlingen = next(s for s in stations if s.id == "harlingen.waddenzee")
    assert harlingen.name == "Harlingen, Waddenzee"
    found = rws.parse_tides(
        fixture("rws_harlingen_heights"),
        fixture("rws_harlingen_kinds"),
        "rws:harlingen.waddenzee",
    )
    assert found.datum == "NAP"
    assert len(found.events) > 35
    assert all(
        a.high != b.high for a, b in zip(found.events, found.events[1:], strict=False)
    )
    assert all(event.time.tzinfo == UTC for event in found.events)
    # Heights are in meters: Harlingen's highs are about a meter above NAP.
    assert 0.3 < max(event.height for event in found.events) < 2.5
    with pytest.raises(ProviderError):
        rws.parse_tides({"Succesvol": False}, {}, "rws:x")
    assert rws.covers(*WADDEN_POINT)
    assert not rws.covers(*SOLENT_POINT)


def chs_payload(start: datetime, values: list[float]) -> list[dict[str, Any]]:
    """Return made-up CHS events, six hours apart: CHS's data can't be passed on."""
    return [
        {"eventDate": (start + timedelta(hours=6 * i)).isoformat(), "value": value}
        for i, value in enumerate(values)
    ]


def test_canadian_hydrographic_service() -> None:
    """Highs and lows are told apart by their neighbors, even two highs together."""
    stations = chs.parse_stations(
        [
            {
                "id": "abc",
                "code": "00490",
                "officialName": "Somewhere",
                "latitude": 44.66,
                "longitude": -63.58,
                "timeSeries": [{"code": "wlp-hilo"}, {"code": "wlp"}],
            },
            {
                "id": "lakes",
                "code": "11690",
                "officialName": "A lake gauge",
                "latitude": 48.4,
                "longitude": -89.2,
                "timeSeries": [{"code": "wlo"}],
            },
        ]
    )
    assert [(s.id, s.code) for s in stations] == [("abc", "00490")]
    found = chs.parse_tides(
        chs_payload(BEGIN, [0.3, 1.6, 0.5, 1.7, 1.65, 0.4]),
        chs_payload(BEGIN, [1.0, 1.1]),
        "chs:abc",
    )
    assert [event.high for event in found.events] == [
        False,
        True,
        False,
        True,
        True,
        False,
    ]
    assert found.datum == "CD"
    assert found.notice is not None
    assert "not to be used for navigation" in found.notice
    assert len(found.hourly) == 2


def test_kartverket() -> None:
    """Norwegian tides are flagged high or low, in cm above chart datum."""
    found = kartverket.parse_tides(
        text_fixture("kartverket_bergen_tab.xml"),
        text_fixture("kartverket_bergen_pre.xml"),
        kartverket.source(60.39, 5.32),
    )
    assert found.name == "Bergen"
    assert found.notice == "©Kartverket"
    assert found.datum == "CD"
    assert all(
        a.high != b.high for a, b in zip(found.events, found.events[1:], strict=False)
    )
    assert len(found.hourly) > 200
    nothing = '<tide><locationdata><nodata info="Sorry."/></locationdata></tide>'
    with pytest.raises(kartverket.NoDataError):
        kartverket.parse_tides(nothing, nothing, "kartverket:0,0")
    assert kartverket.covers(60.39, 5.32)
    assert not kartverket.covers(*WADDEN_POINT)


async def test_worldtides(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """WorldTides answers by position; a refused key is told apart."""
    aioclient_mock.get(worldtides.API, side_effect=worldtides_response())
    session = async_get_clientsession(hass)
    found = await worldtides.async_get_tides(
        session, WORLDTIDES_KEY, *SOLENT_POINT, BEGIN
    )
    assert found.station == worldtides.source(*SOLENT_POINT)
    assert found.datum == "CD"
    assert found.name == "Test gauge"
    assert found.notice is not None
    assert len(found.hourly) == 14 * 24 + 1
    assert found.events[0].high
    # The outputs go as bare flags, as WorldTides documents them.
    url = str(aioclient_mock.mock_calls[0][1])
    assert "?heights&extremes&" in url
    with pytest.raises(worldtides.KeyRejectedError, match="API key is invalid"):
        await worldtides.async_get_tides(session, "wrong", *SOLENT_POINT, BEGIN)
    assert (
        worldtides.parse_tides({"status": 200, "responseDatum": "LAT"}, 200, "x").datum
        == "LAT"
    )
    with pytest.raises(worldtides.KeyRejectedError):
        worldtides.parse_tides({"status": 400, "error": "Not enough credits"}, 400, "x")
    with pytest.raises(ProviderError) as caught:
        worldtides.parse_tides({"status": 500, "error": "Busy"}, 500, "x")
    assert not isinstance(caught.value, worldtides.KeyRejectedError)


async def test_sea_level(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The ocean model's sea level is a rough tide above mean sea level."""
    aioclient_mock.get(
        open_meteo.MARINE_URL, json=fixture("open_meteo_sea_level_solent")
    )
    found = await tides.async_fetch(
        async_get_clientsession(hass), "model:50.7850,-1.3050", BEGIN
    )
    assert found.datum == "MSL"
    assert len(found.hourly) > 150
    assert found.events


async def test_noaa_outside_the_us(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Far from its stations, NOAA's list is null, which is no stations."""
    aioclient_mock.get(
        f"{noaa_coops.STATIONS_URL}/tidepredstations.json", json={"stationList": None}
    )
    assert (
        await noaa_coops.async_tide_stations_near(
            async_get_clientsession(hass), *SOLENT_POINT, 25
        )
        == []
    )


def test_tide_sources() -> None:
    """Sources by position are kept by pin; stations by their ID."""
    solent = SimpleNamespace(
        tide_station="worldtides", latitude=SOLENT_POINT[0], longitude=SOLENT_POINT[1]
    )
    assert tides.key(solent) == "worldtides:50.7850,-1.3050"
    assert tides.provider("worldtides:50.7850,-1.3050") == "worldtides"
    assert tides.provider("9410170") == "noaa"
    assert tides.provider("rws:harlingen.waddenzee") == "rws"
    assert tides.provider("model") == "model"
    now = WORLD_RECORDED
    kept = Tides(
        "worldtides:1,2",
        (),
        ((now + timedelta(days=9), 1.0),),
        datum="CD",
    )
    assert not tides.stale(kept, now - timedelta(days=4), now)
    assert tides.stale(kept, now - timedelta(days=4), now + timedelta(days=2))
    daily = Tides("9410170", ())
    assert not tides.stale(daily, now - timedelta(hours=1), now)
    assert tides.stale(daily, now - timedelta(days=1), now)


def test_nws_alerts_at_a_pin() -> None:
    """A lake's alerts for its pin are all kept under the pin."""
    found = nws.parse_alerts(fixture("nws_alerts_lake"), None, "nws:39.0900,-120.0400")
    assert [alert.event for alert in found] == ["Lake Wind Advisory"]
    assert found[0].zone == "nws:39.0900,-120.0400"
    assert warning_group(found[0].event) is WarningGroup.ADVISORY


def test_canadian_warnings() -> None:
    """Canada's warnings run from when they're issued to the end of the next day."""
    (area,) = eccc.parse_areas(fixture("eccc_areas_halifax"))
    assert area.id == "m0000053"
    assert area.parts == ()
    zone = ZoneInfo("America/Halifax")
    found = eccc.parse_warnings(fixture("eccc_area_m0000053"), area.id, zone)
    assert found
    for alert in found:
        assert alert.zone.startswith("eccc:m0000053/")
        assert alert.end.astimezone(zone).hour == 0
        assert alert.end - alert.start < timedelta(days=2)
        assert warning_group(alert.event) is not None
    whole = SimpleNamespace(
        marine_zone="eccc:m0000053", latitude=44.63, longitude=-63.55
    )
    assert all(alerts.applies(alert, alerts.key(whole) or "") for alert in found)
    assert not alerts.applies(found[0], "eccc:m0000053/Somewhere else")


def test_canadian_forecast() -> None:
    """Canada's written forecast, in English and French, on the days it's about."""
    text = eccc.parse_forecast(fixture("eccc_area_m0000053"))
    assert text is not None
    assert text.provider == "eccc"
    assert text.issued == datetime(2026, 11, 3, 14, 0, tzinfo=UTC)
    regular, *extended = text.periods
    # The regular forecast is about the day it's issued and the next, wind first.
    assert regular.dates == (date(2026, 11, 3), date(2026, 11, 4))
    assert regular.name == {
        "en": "Today Tonight and Wednesday",
        "fr": "Aujourd'hui cette nuit et mercredi",
    }
    assert regular.text["en"].startswith("Wind light increasing")
    assert regular.text["en"].endswith("Temperatures near plus 11.")
    assert regular.text["fr"].startswith("Vent léger")
    assert [(period.name["en"], period.dates) for period in extended] == [
        ("Thursday", (date(2026, 11, 5),)),
        ("Friday", (date(2026, 11, 6),)),
        ("Saturday", (date(2026, 11, 7),)),
    ]
    assert text.on(date(2026, 11, 4)) == [regular]
    assert extended[0].name["fr"] == "Jeudi"


def _split_area(regular_issued: str, extended_issued: str) -> dict[str, Any]:
    """Return a made-up area split in two parts, as ECCC sends it."""

    def words(en: str, fr: str) -> dict[str, str]:
        return {"en": en, "fr": fr}

    def part(name: str, wind: str) -> dict[str, Any]:
        return {
            "name": words(name, f"{name} (fr)"),
            "weatherCondition": {
                "periodOfCoverage": words(
                    "Tonight and Friday.", "ce soir et vendredi."
                ),
                "airTemperature": words("Temperatures near zero.", "Près de zéro."),
                "wind": words(wind, f"Vent {wind}"),
            },
        }

    return {
        "properties": {
            "regularForecast": {
                "issuedDatetimeLocal": regular_issued,
                "locations": [
                    part("Made-up Bay - northern half", "Wind north 15 knots."),
                    part("Made-up Bay - southern half", "Wind south 10 knots."),
                ],
            },
            "extendedForecast": {
                "issuedDatetimeLocal": extended_issued,
                "locations": [
                    {
                        "name": words(name, name),
                        "weatherCondition": {
                            "forecastPeriods": [
                                {
                                    "name": words(day, day),
                                    "value": words(f"{name} {day}.", f"{name} {day}."),
                                }
                                for day in ("Friday", "Saturday", "Sunday")
                            ]
                        },
                    }
                    for name in (
                        "Made-up Bay - northern half",
                        "Made-up Bay - southern half",
                    )
                ],
            },
        }
    }


def test_canadian_forecast_for_a_part() -> None:
    """A split area's forecast is the spot's part, or every part, by name.

    The extended forecast can be a day older than the regular one, so its
    days are counted from its own issue, and a day both cover is the
    regular forecast's.
    """
    area = _split_area("2026-12-10T17:00:00-05:00", "2026-12-09T15:30:00-05:00")
    south = eccc.parse_forecast(area, "Made-up Bay - southern half")
    assert south is not None
    assert south.issued == datetime(2026, 12, 10, 22, 0, tzinfo=UTC)
    regular, *extended = south.periods
    assert regular.name == {"en": "Tonight and Friday", "fr": "Ce soir et vendredi"}
    assert regular.text["en"] == "Wind south 10 knots. Temperatures near zero."
    assert [(period.name["en"], period.dates[0].day) for period in extended] == [
        ("Saturday", 12),
        ("Sunday", 13),
    ]
    assert extended[0].text["en"] == "Made-up Bay - southern half Saturday."
    whole = eccc.parse_forecast(area)
    assert whole is not None
    assert [period.name["en"] for period in whole.periods[:2]] == [
        "Made-up Bay - northern half: Tonight and Friday",
        "Made-up Bay - southern half: Tonight and Friday",
    ]
    # Every part's days would say much the same, so the whole area has the first's.
    assert len(whole.periods) == 4
    assert eccc.parse_forecast(area, "Somewhere else") is None
    # Out of season, an area has no forecast.
    assert eccc.parse_forecast({"properties": {"regularForecast": {}}}) is None
    with pytest.raises(ProviderError):
        eccc.parse_forecast(
            {"properties": {"regularForecast": {"issuedDatetimeLocal": "soon"}}}
        )


def test_written_forecast_keys() -> None:
    """A spot's written forecast comes from its NWS zone or Canadian area."""

    def spot(source: str | None) -> Any:
        return SimpleNamespace(marine_zone=source, latitude=44.63, longitude=-63.55)

    assert alerts.text_key(spot("PZZ740")) == "PZZ740"
    assert alerts.text_key(spot("eccc:m0000053")) == "eccc:m0000053"
    assert alerts.text_key(spot("eccc:m1/Part")) == "eccc:m1/Part"
    assert alerts.text_key(spot("nws")) is None
    assert alerts.text_key(spot("meteoalarm")) is None
    assert alerts.text_key(spot(None)) is None


def test_warning_groups_abroad() -> None:
    """Lake, Canadian and European warnings each set a minimum rating."""
    assert warning_group("Lake Wind Advisory") is WarningGroup.ADVISORY
    assert warning_group("Strong wind warning") is WarningGroup.ADVISORY
    assert warning_group("Gale warning") is WarningGroup.GALE
    assert warning_group("Squall watch") is WarningGroup.WATCH
    assert warning_group("Flood Watch") is None
    assert warning_group("Yellow wind warning") is WarningGroup.ADVISORY
    assert warning_group("Orange wind warning") is WarningGroup.GALE
    assert warning_group("Orange thunderstorm warning") is WarningGroup.STORM
    assert warning_group("Red fog warning") is WarningGroup.FOG_AND_SPRAY
    assert warning_group("Yellow rain warning") is None


def test_meteoalarm_feed() -> None:
    """A feed's warnings are read once each, with their regions or outlines."""
    found = meteoalarm.parse_feed(text_fixture("meteoalarm_nl.xml"))
    assert found
    assert all(warning.level in meteoalarm.LEVELS for warning in found)
    flushing = next(warning for warning in found if "NL801" in warning.regions)
    assert flushing.event == "Yellow wind warning"
    assert flushing.link.startswith("https://feeds.meteoalarm.org/")
    assert flushing.expires > flushing.onset
    italy = meteoalarm.parse_feed(text_fixture("meteoalarm_it.xml"))
    assert {warning.kind for warning in italy} >= {"wind"}
    # One warning listed for two regions is read once.
    entry = text_fixture("meteoalarm_nl.xml")
    first = entry[entry.index("<entry>") : entry.index("</entry>") + 8]
    twice = first.replace("NL801", "NL802")
    merged = meteoalarm.parse_feed(f"<feed>{first}{twice}</feed>")
    assert len(merged) == 1
    assert merged[0].regions == ("NL801", "NL802")
    # Titles write a coastal event as one word; a yellow one rates as an advisory.
    coastal = re.sub(
        r"<title>\w+ \w+ Warning", "<title>Yellow Coastalevent Warning", first
    )
    (warning,) = meteoalarm.parse_feed(f"<feed>{coastal}</feed>")
    assert warning.event == "Yellow coastal event warning"
    assert warning_group(warning.event) is WarningGroup.ADVISORY
    with pytest.raises(ProviderError):
        meteoalarm.parse_feed("<html>busy</html>")
    # A warning that can't be read is left out, and the rest are kept.
    no_end = re.compile(r"<cap:expires>[^<]*</cap:expires>")
    kept = meteoalarm.parse_feed(no_end.sub("", entry, count=1))
    regions = {region for warning in kept for region in warning.regions}
    assert "NL801" not in regions
    assert {"NL802", "NL803"} <= regions
    with pytest.raises(ProviderError, match="no time"):
        meteoalarm.parse_feed(f"<feed>{no_end.sub('', first)}</feed>")


def test_meteoalarm_details() -> None:
    """A warning's text is read in English, with its sender."""
    (path,) = list((text_fixture.__globals__["FIXTURES"]).glob("meteoalarm_cap_*.xml"))
    details = meteoalarm.parse_details(path.read_text())
    assert details.sender == "KNMI Royal Netherlands Meteorological Institute"
    assert details.text is not None
    assert "NE-6" in details.text


def test_meteoalarm_regions() -> None:
    """A pin takes its own regions, those close by, or the nearest out at sea."""
    body = json.dumps(meteoalarm_geocodes()).encode()
    table = meteoalarm.parse_regions(body)
    assert len(table) == 7
    wadden = meteoalarm.place(*WADDEN_POINT, table)
    assert set(wadden.regions) == {"NL806", "NL809"}
    assert wadden.services == ("KNMI",)
    garda = meteoalarm.place(*GARDA_POINT, table)
    assert set(garda.regions) == {"IT002", "IT003", "IT006"}
    offshore = meteoalarm.place(51.6, 3.0, table)
    assert offshore.regions == ("NL801",)
    solent = meteoalarm.place(*SOLENT_POINT, table)
    assert solent.regions == ()
    assert solent.countries == ("UK",)
    warning = meteoalarm.parse_feed(text_fixture("meteoalarm_nl.xml"))[0]
    flushing = meteoalarm.place(*VLISSINGEN_POINT, table)
    assert meteoalarm.applies(warning, flushing, *VLISSINGEN_POINT) == (
        "NL801" in warning.regions
    )
    outlined = meteoalarm.Warning(
        level="yellow",
        kind="fog",
        area="A box",
        regions=(),
        outlines=(((50.0, -2.0), (51.0, -2.0), (51.0, -1.0), (50.0, -1.0)),),
        onset=BEGIN,
        expires=BEGIN + timedelta(hours=6),
        sent=BEGIN,
        link="https://feeds.meteoalarm.org/x",
    )
    assert meteoalarm.applies(outlined, solent, *SOLENT_POINT)
    assert not meteoalarm.applies(outlined, wadden, *WADDEN_POINT)
    with pytest.raises(ProviderError):
        meteoalarm.parse_regions(b'{"features": [{"properties": 1}]}')
    with pytest.raises(ProviderError):
        meteoalarm.parse_regions(b'{"features": ["\xff"]}')


async def test_meteoalarm_files_on_later_pages(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The newest file of region outlines is found on any page of the list."""
    older = [
        {"name": f"MeteoAlarm_Geocodes_2025_{month:02}_01.json"}
        for month in range(1, 13)
    ]
    others = [{"name": f"Document_{number:03}.pdf"} for number in range(88)]
    aioclient_mock.get(
        meteoalarm.GEOCODES_LIST, params={"page": 1}, json=older + others
    )
    aioclient_mock.get(
        meteoalarm.GEOCODES_LIST,
        params={"page": 2},
        json=[{"name": "MeteoAlarm_Geocodes_2026_07_31.json"}],
    )
    name = await meteoalarm.async_geocodes_name(async_get_clientsession(hass))
    assert name == "MeteoAlarm_Geocodes_2026_07_31.json"
    assert aioclient_mock.call_count == 2


def test_warning_sources() -> None:
    """Warning sources are named for their provider; zones are the NWS's."""
    assert alerts.provider("PZZ740") == "nws"
    assert alerts.provider("nws") == "nws"
    assert alerts.provider("meteoalarm") == "meteoalarm"
    assert alerts.provider("eccc:m0000144/Western Lake Ontario") == "eccc"
    spot = SimpleNamespace(marine_zone="meteoalarm", latitude=53.18, longitude=5.38)
    assert alerts.key(spot) == "meteoalarm:53.1800,5.3800"
    assert alerts.pin("meteoalarm:53.1800,5.3800") == (53.18, 5.38)


def meteoalarm_entry(
    title: str,
    *,
    status: str = "Actual",
    message: str = "Alert",
    onset: str = "2026-11-03T10:00:00+00:00",
    expires: str = "2026-11-04T10:00:00+00:00",
    link: str = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-x/made-up",
) -> str:
    """Return a made-up feed entry for Flushing's region."""
    return (
        "<entry><cap:geocode><valueName>EMMA_ID</valueName><value>NL801</value>"
        "</cap:geocode><cap:areaDesc>Flushing</cap:areaDesc>"
        "<cap:sent>2026-11-03T10:00:00+00:00</cap:sent>"
        f"<cap:expires>{expires}</cap:expires><cap:onset>{onset}</cap:onset>"
        f"<cap:message_type>{message}</cap:message_type>"
        f"<cap:status>{status}</cap:status>"
        f'<link type="application/cap+xml" href="{link}"/>'
        f"<title>{title} issued for The Netherlands - Flushing</title></entry>"
    )


def test_meteoalarm_tests_and_cancellations() -> None:
    """Tests, exercises and cancellations aren't warnings, as with the NWS."""
    entries = [
        meteoalarm_entry("Red Wind Warning", status="Test", link="https://x/1"),
        meteoalarm_entry("Red Wind Warning", status="Exercise", link="https://x/2"),
        meteoalarm_entry("Orange Wind Warning", message="Cancel", link="https://x/3"),
        meteoalarm_entry("Yellow Wind Warning", message="Update", link="https://x/4"),
    ]
    found = meteoalarm.parse_feed(f"<feed>{''.join(entries)}</feed>")
    assert [warning.event for warning in found] == ["Yellow wind warning"]
    # An entry that doesn't say its status is kept.
    unsaid = meteoalarm_entry("Red Wind Warning").replace(
        "<cap:status>Actual</cap:status>", ""
    )
    assert len(meteoalarm.parse_feed(f"<feed>{unsaid}</feed>")) == 1


def test_meteoalarm_two_warnings_in_one_message() -> None:
    """A second warning under the same link isn't merged into the first."""
    rain = meteoalarm_entry(
        "Yellow Rain Warning",
        onset="2026-11-03T06:00:00+00:00",
        expires="2026-11-03T12:00:00+00:00",
    )
    wind = meteoalarm_entry(
        "Orange Wind Warning",
        onset="2026-11-03T12:00:00+00:00",
        expires="2026-11-04T06:00:00+00:00",
    )
    found = meteoalarm.parse_feed(f"<feed>{rain}{wind}{wind}</feed>")
    assert [warning.event for warning in found] == [
        "Yellow rain warning",
        "Orange wind warning",
    ]
    assert found[0].link == found[1].link
    assert found[0].key != found[1].key
    assert warning_group(found[1].event) is WarningGroup.GALE
    # Each takes its own text from the message.
    message = (
        "<alert>"
        + "".join(
            "<info><language>en-GB</language>"
            "<parameter><valueName>awareness_level</valueName>"
            f"<value>{level}</value></parameter>"
            "<parameter><valueName>awareness_type</valueName>"
            f"<value>{kind}</value></parameter>"
            f"<description>{text}</description></info>"
            for level, kind, text in (
                ("2; yellow; Moderate", "10; Rain", "Heavy rain."),
                ("3; orange; Severe", "1; Wind", "Gales."),
            )
        )
        + "</alert>"
    )
    assert meteoalarm.parse_details(message, "orange", "wind").text == "Gales."
    assert meteoalarm.parse_details(message, "yellow", "rain").text == "Heavy rain."
    assert meteoalarm.parse_details(message).text == "Heavy rain."


def test_times_need_offsets_abroad() -> None:
    """A time that doesn't say its offset from UTC is never read as local."""
    naive = meteoalarm_entry(
        "Red Wind Warning",
        onset="2026-11-03T10:00:00",
        link="https://x/naive",
    )
    kept = meteoalarm_entry("Yellow Fog Warning", link="https://x/kept")
    found = meteoalarm.parse_feed(f"<feed>{naive}{kept}</feed>")
    assert [warning.event for warning in found] == ["Yellow fog warning"]
    area = fixture("eccc_area_m0000053")
    area["properties"]["lastUpdated"] = "2026-11-03T13:54:34"
    with pytest.raises(ProviderError, match="offset"):
        eccc.parse_warnings(area, "m0000053", UTC)
    with pytest.raises(ProviderError, match="offset"):
        chs.parse_tides(
            [{"eventDate": "2026-11-03T10:00:00", "value": 1.0}], [], "chs:abc"
        )
    pre = text_fixture("kartverket_bergen_pre.xml")
    tab = text_fixture("kartverket_bergen_tab.xml").replace("+00:00", "")
    with pytest.raises(ProviderError, match="offset"):
        kartverket.parse_tides(tab, pre, "kartverket:0,0")
    heights = fixture("rws_harlingen_heights")
    heights["WaarnemingenLijst"][0]["MetingenLijst"][0]["Tijdstip"] = (
        "2026-11-02T02:08:00.000"
    )
    with pytest.raises(ProviderError, match="offset"):
        rws.parse_tides(heights, fixture("rws_harlingen_kinds"), "rws:x")


def test_odd_answers_abroad() -> None:
    """Answers in an unexpected shape are errors, not crashes."""
    with pytest.raises(ProviderError):
        eccc.parse_warnings(
            {"properties": {"lastUpdated": "2026-11-03T13:54:34Z", "warnings": [1]}},
            "m1",
            UTC,
        )
    with pytest.raises(ProviderError):
        eccc.parse_areas(
            {
                "features": [
                    {
                        "id": "m1",
                        "properties": {
                            "area": {"value": {"en": "A"}},
                            "regularForecast": {"locations": ["odd"]},
                        },
                    }
                ]
            }
        )
    with pytest.raises(ProviderError):
        chs.parse_stations(
            [
                {
                    "id": "a",
                    "officialName": "A",
                    "latitude": 1,
                    "longitude": 2,
                    "timeSeries": ["odd"],
                }
            ]
        )
    catalogue = fixture("rws_catalogue")
    catalogue["AquoMetadataLijst"][0]["Compartiment"] = "OW"
    with pytest.raises(ProviderError):
        rws.parse_stations(catalogue)
    with pytest.raises(ProviderError):
        rws.parse_tides({"Succesvol": True, "WaarnemingenLijst": ["odd"]}, {}, "x")
    # A NaN height is missing, and left out.
    found = chs.parse_tides(
        chs_payload(BEGIN, [0.3, math.nan, 1.6, 0.5]), [], "chs:abc"
    )
    assert [event.height for event in found.events] == [0.3, 1.6, 0.5]


async def test_ids_stay_in_their_path(hass: HomeAssistant) -> None:
    """An ID put in an address can't reach another of the service's pages."""
    session = async_get_clientsession(hass)
    answers = AsyncMock(return_value=[])
    with patch.object(chs, "fetch_json", answers):
        await chs.async_get_tides(session, "../stations", BEGIN)
    assert "/stations/..%2Fstations/data" in answers.call_args.args[1]
    answers = AsyncMock(
        return_value={"properties": {"lastUpdated": "2026-11-03T13:54:34Z"}}
    )
    with patch.object(eccc, "fetch_json", answers):
        await eccc.async_get_warnings(session, "m1/../m2", UTC)
    assert answers.call_args.args[1].endswith("/items/m1%2F..%2Fm2")


async def test_region_outlines_have_a_size_limit(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A file of outlines far bigger than MeteoAlarm's is refused."""
    name = "MeteoAlarm_Geocodes_2026_07_31.json"
    aioclient_mock.get(meteoalarm.GEOCODES_URL.format(name=name), text="x" * 5000)
    session = async_get_clientsession(hass)
    with (
        patch.object(meteoalarm, "GEOCODES_BYTES", 1000),
        pytest.raises(ProviderError, match="more than"),
    ):
        await meteoalarm.async_get_geocodes(session, name)
    assert meteoalarm.GEOCODES_BYTES > 33 * 1024 * 1024


async def test_nws_alerts_end_in_local_days(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An NWS alert with no end runs to the end of the next day where SailCast is."""
    payload = fixture("nws_alerts")
    payload["features"][0]["properties"]["ends"] = None
    aioclient_mock.get(f"{nws.API}/alerts/active", json=payload)
    zone = ZoneInfo("America/Los_Angeles")
    fetched = await alerts.async_fetch(
        async_get_clientsession(hass), {"PZZ745"}, zone, {}, {}
    )
    (alert,) = fetched.alerts
    # It starts at 1 PM on the 3rd, after its message expires at 4 AM.
    assert alert.end == datetime(2026, 11, 5, tzinfo=zone)


async def test_worldtides_empty_answer(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An empty answer is an error that doesn't show the key."""
    aioclient_mock.get(worldtides.API, text="")
    with pytest.raises(ProviderError) as caught:
        await worldtides.async_get_tides(
            async_get_clientsession(hass), WORLDTIDES_KEY, *SOLENT_POINT, BEGIN
        )
    assert WORLDTIDES_KEY not in str(caught.value)
