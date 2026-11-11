"""Tests for CLI collector station selection."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from polyweather.data.nws_cli import CliProduct
from polyweather.domain.models import Venue
from polyweather.domain.stations import get_station
from scripts.collect_cli import _labels, _parse_stations, _stations_for_icao


def test_cli_collector_selects_only_us_venue_station() -> None:
    stations = _stations_for_icao("KLAX")
    assert stations
    assert {station.venue for station in stations} == {Venue.POLYMARKET_US}


def test_cli_collector_rejects_global_station() -> None:
    assert _stations_for_icao("KDEN") == ()
    with pytest.raises(SystemExit):
        _parse_stations("KDEN")


def test_cli_labels_are_scoped_to_product_id() -> None:
    station = get_station(Venue.POLYMARKET_US, "KLAX")
    assert station is not None
    product = CliProduct(
        product_id="product-uuid",
        location="LAX",
        issuing_office="KLOX",
        issuance_time=datetime(2026, 11, 10, 9, 40, tzinfo=UTC),
        date_local=date(2026, 11, 9),
        high_f=Decimal("86"),
        low_f=Decimal("64"),
        raw="",
    )
    labels = _labels(product, station)
    assert len(labels) == 2
    assert {label.input_source for label in labels} == {"nws_api:product-uuid"}
    assert {label.station_id for label in labels} == {"polymarket_us:KLAX"}
