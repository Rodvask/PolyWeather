from __future__ import annotations

from polyweather.domain.models import SettlementSource, Unit, Venue
from polyweather.domain.stations import (
    all_stations,
    get_station,
    get_station_by_slug_city,
    require_station,
    trading_stations,
)


def test_trading_stations_are_active_global_routine_metar_stations() -> None:
    stations = trading_stations()
    icaos = {station.icao for station in stations}
    assert {"KLAX", "KDEN", "EGLC"} <= icaos
    assert "HKO" not in icaos
    assert all(station.venue is Venue.POLYMARKET_GLOBAL for station in stations)
    assert all(station.active for station in stations)
    assert all(station.source is SettlementSource.METAR_ROUTINE for station in stations)
    assert len({station.station_id for station in stations}) == len(stations)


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
