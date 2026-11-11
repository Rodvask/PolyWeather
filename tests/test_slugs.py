from __future__ import annotations

from datetime import date

from polyweather.domain.models import Venue
from polyweather.domain.slugs import (
    is_weather_event_slug,
    parse_weather_event_slug,
    weather_event_slug,
)
from polyweather.domain.stations import get_station_by_slug_city


def test_build_weather_event_slug() -> None:
    assert (
        weather_event_slug("highest", "nyc", date(2026, 11, 10))
        == "highest-temperature-in-nyc-on-november-10-2026"
    )


def test_round_trip_slug() -> None:
    parsed = parse_weather_event_slug("lowest-temperature-in-sao-paulo-on-november-10-2026")
    assert parsed is not None
    assert parsed.kind == "lowest"
    assert parsed.city_slug == "sao-paulo"
    assert parsed.date == date(2026, 11, 10)
    assert weather_event_slug(parsed.kind, parsed.city_slug, parsed.date) == (
        "lowest-temperature-in-sao-paulo-on-november-10-2026"
    )


def test_invalid_slug_is_rejected() -> None:
    assert parse_weather_event_slug("will-it-rain-on-november-10-2026") is None
    assert parse_weather_event_slug("highest-temperature-in-nyc-on-february-30-2026") is None
    assert is_weather_event_slug("highest-temperature-in-nyc-on-november-10-2026")


def test_station_lookup_by_slug_city() -> None:
    station = get_station_by_slug_city("nyc", Venue.POLYMARKET_GLOBAL)
    assert station is not None
    assert station.icao == "KLGA"

    station = get_station_by_slug_city("sao-paulo", Venue.POLYMARKET_GLOBAL)
    assert station is not None
    assert station.icao == "SBGR"


def test_station_lookup_is_venue_scoped() -> None:
    assert get_station_by_slug_city("london", Venue.POLYMARKET_US) is None
    station = get_station_by_slug_city("nyc", Venue.POLYMARKET_US)
    assert station is not None
    assert station.icao == "KNYC"
