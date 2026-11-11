from __future__ import annotations

from decimal import Decimal
from typing import Any

from polyweather.data.gamma import parse_gamma_event
from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.catalog import (
    build_catalogs,
    build_event_catalog,
    resolution_icao,
    validate_ladder,
)
from polyweather.domain.models import (
    BracketKind,
    SettlementSource,
    SettlementStatistic,
    Unit,
)


def _market(index: int, label: str) -> dict[str, Any]:
    return {
        "id": str(index),
        "question": f"Will the highest temperature in London be {label} on November 10?",
        "groupItemTitle": label,
        "slug": f"london-{index}",
        "conditionId": f"0x{index:064x}",
        "clobTokenIds": [f"yes-{index}", f"no-{index}"],
        "outcomes": ["Yes", "No"],
        "outcomePrices": ["0.5", "0.5"],
        "version": "v1",
        "fees": {},
        "orderMinSize": "5",
        "orderPriceMinTickSize": "0.001",
        "negRisk": True,
        "acceptingOrders": True,
        "closed": False,
        "endDate": "2026-11-10T12:00:00Z",
        "description": "Routine METAR observations for EGLC on 10 Nov 2026.",
    }


def _event(labels: list[str], *, resolution_source: str | None = None) -> Any:
    raw: dict[str, Any] = {
        "id": "event-1",
        "slug": "highest-temperature-in-london-on-november-10-2026",
        "title": "Highest temperature in London on November 10?",
        "active": True,
        "closed": False,
        "negRisk": True,
        "markets": [_market(index, label) for index, label in enumerate(labels)],
    }
    if resolution_source is not None:
        raw["resolutionSource"] = resolution_source
    return parse_gamma_event(raw)


def _ladder_labels() -> list[str]:
    return ["15°C or below"] + [f"{value}°C" for value in range(16, 25)] + ["25°C or above"]


def test_build_event_catalog_maps_station_and_spec() -> None:
    catalog = build_event_catalog(_event(_ladder_labels()))
    assert catalog is not None
    assert catalog.station.icao == "EGLC"
    assert catalog.ref.city_slug == "london"
    assert len(catalog.markets) == 11
    assert catalog.errors == ()
    first = catalog.markets[0]
    assert first.spec.station_id == "polymarket_global:EGLC"
    assert first.spec.unit is Unit.C
    assert first.spec.source is SettlementSource.METAR_ROUTINE
    assert first.spec.statistic is SettlementStatistic.HIGHEST
    assert first.spec.fallback_sources == (SettlementSource.WEATHER_UNDERGROUND,)
    assert first.spec.date_local.isoformat() == "2026-11-10"
    assert first.yes_token == "yes-0"
    assert first.no_token == "no-0"
    assert len(first.spec.rule_hash) == 64


def test_catalog_flags_resolution_station_mismatch() -> None:
    assert resolution_icao("https://www.weather.gov/wrh/timeseries?site=kbkf") == "KBKF"
    assert resolution_icao("https://aviationweather.gov/api/data/metar?ids=EGLC") == "EGLC"
    assert resolution_icao("") is None

    mismatched = build_event_catalog(
        _event(
            _ladder_labels(),
            resolution_source="https://www.weather.gov/wrh/timeseries?site=kbkf",
        )
    )
    assert mismatched is not None
    assert mismatched.resolution_icao == "KBKF"
    assert any("resolution station KBKF" in error for error in mismatched.errors)

    matched = build_event_catalog(
        _event(
            _ladder_labels(),
            resolution_source="https://aviationweather.gov/api/data/metar?ids=EGLC",
        )
    )
    assert matched is not None
    assert matched.resolution_icao == "EGLC"
    assert not any("resolution station" in error for error in matched.errors)


def test_ladder_validation_detects_gap() -> None:
    labels = _ladder_labels()
    labels.remove("18°C")
    catalog = build_event_catalog(_event(labels))
    assert catalog is not None
    assert any("gap/overlap" in error for error in catalog.errors)


def test_ladder_validation_detects_wrong_width() -> None:
    brackets = (
        parse_bracket_label("15°C or below"),
        parse_bracket_label("16-18°C"),
        parse_bracket_label("19°C or above"),
    )
    errors = validate_ladder(brackets, expected_width=Decimal(1))
    assert any("width" in error for error in errors)


def test_ladder_validation_rejects_mixed_units() -> None:
    brackets = (
        parse_bracket_label("15°C or below"),
        parse_bracket_label("16°F"),
        parse_bracket_label("17°C or above"),
    )
    errors = validate_ladder(brackets, expected_width=1)
    assert any("mixed units" in error for error in errors)


def test_catalog_skips_unknown_city() -> None:
    event = parse_gamma_event(
        {
            "id": "event-2",
            "slug": "highest-temperature-in-atlantis-on-november-10-2026",
            "markets": [],
        }
    )
    assert build_event_catalog(event) is None
    assert build_catalogs((event,)) == ()


def test_hong_kong_catalog_uses_hko_source() -> None:
    labels = ["15°C or below"] + [f"{value}°C" for value in range(16, 25)] + ["25°C or above"]
    event = parse_gamma_event(
        {
            "id": "event-3",
            "slug": "highest-temperature-in-hong-kong-on-november-10-2026",
            "markets": [_market(index, label) for index, label in enumerate(labels)],
        }
    )
    catalog = build_event_catalog(event)
    assert catalog is not None
    assert catalog.station.icao == "HKO"
    assert catalog.markets[0].spec.source is SettlementSource.HKO
    assert catalog.markets[0].spec.fallback_sources == ()


def test_yes_token_follows_outcome_order_not_position() -> None:
    market = _market(0, "15°C or below")
    market["outcomes"] = ["No", "Yes"]
    market["clobTokenIds"] = ["no-token", "yes-token"]
    event = parse_gamma_event(
        {
            "id": "event-4",
            "slug": "highest-temperature-in-london-on-november-10-2026",
            "markets": [market],
        }
    )
    catalog = build_event_catalog(event)
    assert catalog is not None
    assert catalog.markets[0].yes_token == "yes-token"
    assert catalog.markets[0].no_token == "no-token"


def test_catalog_rejects_ambiguous_outcomes() -> None:
    market = _market(0, "15°C or below")
    market["outcomes"] = ["Up", "Down"]
    event = parse_gamma_event(
        {
            "id": "event-5",
            "slug": "highest-temperature-in-london-on-november-10-2026",
            "markets": [market],
        }
    )
    catalog = build_event_catalog(event)
    assert catalog is not None
    assert catalog.markets == ()
    assert any("non-binary" in error for error in catalog.errors)


def test_ladder_validation_checks_tail_connections() -> None:
    brackets = (
        parse_bracket_label("10°C or below"),
        parse_bracket_label("11-12°C"),
        parse_bracket_label("14°C or above"),
    )
    errors = validate_ladder(brackets, expected_width=1)
    assert any("gap/overlap" in error for error in errors)
    assert all(bracket.kind is not BracketKind.CLOSED for bracket in brackets[::2])
