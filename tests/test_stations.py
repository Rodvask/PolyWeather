from __future__ import annotations

from decimal import Decimal

from polyweather.domain.models import SettlementSource, Unit, Venue
from polyweather.domain.stations import (
    all_stations,
    get_station,
    get_station_by_slug_city,
    initial_stations,
    require_station,
)


def test_registry_contains_initial_stations() -> None:
    stations = initial_stations()
    assert [station.icao for station in stations] == ["KLAX", "KHOU", "KDEN", "KSEA", "KMIA"]
    assert all(station.unit is Unit.F for station in stations)
    assert all(station.bracket_width == Decimal(2) for station in stations)
    assert all(
        station.latitude is not None and station.longitude is not None for station in stations
    )


def test_denver_has_distinct_settlement_station() -> None:
    assert get_station_by_slug_city("denver").icao == "KDEN"  # type: ignore[union-attr]
    station = require_station(Venue.POLYMARKET_GLOBAL, "KBKF")
    assert station.timezone == "America/Denver"
    assert station.unit is Unit.F
    assert station.source is SettlementSource.METAR_ROUTINE


def test_international_station_uses_celsius() -> None:
    station = require_station(Venue.POLYMARKET_GLOBAL, "EGLC")
    assert station.timezone == "Europe/London"
    assert station.unit is Unit.C
    assert station.source is SettlementSource.METAR_ROUTINE


def test_hong_kong_uses_hko_source() -> None:
    station = require_station(Venue.POLYMARKET_GLOBAL, "HKO")
    assert station.source is SettlementSource.HKO
    assert station.timezone == "Asia/Hong_Kong"


def test_polymarket_us_uses_cli_station_mapping() -> None:
    station = require_station(Venue.POLYMARKET_US, "KNYC")
    assert station.source is SettlementSource.NWS_CLI
    assert station.icao == "KNYC"


def test_unknown_station_returns_none() -> None:
    assert get_station(Venue.POLYMARKET_GLOBAL, "XXXX") is None


def test_registry_has_expected_scope() -> None:
    assert len(all_stations()) >= 50
