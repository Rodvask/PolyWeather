from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from polyweather.data.gamma import parse_gamma_event
from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.catalog import (
    build_catalogs,
    build_event_catalog,
    resolution_icao,
    select_preferred_catalogs,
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


def _denver_event(resolution_source: str) -> Any:
    labels = (
        ["65°F or below"]
        + [f"{value}-{value + 1}°F" for value in range(66, 76, 2)]
        + ["76°F or above"]
    )
    raw: dict[str, Any] = {
        "id": "event-denver",
        "slug": "highest-temperature-in-denver-on-november-10-2026",
        "title": "Highest temperature in Denver on November 10?",
        "active": True,
        "closed": False,
        "negRisk": True,
        "resolutionSource": resolution_source,
        "markets": [_market(index, label) for index, label in enumerate(labels)],
    }
    return parse_gamma_event(raw)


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


def test_build_event_catalog_keeps_cross_unit_market_ladder() -> None:
    labels = (
        ["55°F or below"]
        + [f"{value}-{value + 1}°F" for value in range(56, 66, 2)]
        + ["66°F or higher"]
    )
    catalog = build_event_catalog(_event(labels))
    assert catalog is not None
    assert catalog.station.unit is Unit.C
    assert catalog.errors == ()
    assert catalog.markets[0].bracket.unit is Unit.F
    assert catalog.markets[0].spec.unit is Unit.F
    assert catalog.markets[0].spec.bracket_width == Decimal(2)


def test_build_event_catalog_infers_unit_for_implicit_tail_label() -> None:
    labels = ["55°F or below", "56-57°F", "58 or higher"]
    catalog = build_event_catalog(_event(labels))
    assert catalog is not None
    assert catalog.errors == ()
    assert all(item.bracket.unit is Unit.F for item in catalog.markets)
    assert catalog.markets[-1].bracket.kind is BracketKind.UPPER_TAIL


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


def test_catalog_resolves_kbkf_for_denver() -> None:
    catalog = build_event_catalog(_denver_event("https://www.weather.gov/wrh/timeseries?site=kbkf"))
    assert catalog is not None
    assert catalog.station.icao == "KBKF"
    assert catalog.station.station_id == "polymarket_global:KBKF"
    assert catalog.station.slug_city == "denver"
    assert catalog.resolution_icao == "KBKF"
    assert not any("resolution station" in error for error in catalog.errors)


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


def test_v2_catalog_uses_position_ids_and_skips_unavailable_outcome() -> None:
    labels = _ladder_labels()
    markets = []
    for index, label in enumerate(labels):
        market = _market(index, label)
        market["version"] = "v2"
        market["positionIds"] = [f"position-yes-{index}", f"position-no-{index}"]
        markets.append(market)
    markets.append(
        {
            **_market(99, "Official temperature unavailable"),
            "version": "v2",
            "positionIds": ["position-yes-99", "position-no-99"],
        }
    )
    event = parse_gamma_event(
        {
            "id": "event-v2",
            "slug": "polyv2-highest-temperature-in-london-on-november-10-2026",
            "markets": markets,
        }
    )
    catalog = build_event_catalog(event)
    assert catalog is not None
    assert len(catalog.markets) == 11
    assert catalog.errors == ()
    assert catalog.markets[0].yes_token == "position-yes-0"
    assert catalog.markets[0].no_token == "position-no-0"


def _protocol_event(version: str, *, two_sided: int = 0) -> Any:
    markets = []
    for index, label in enumerate(_ladder_labels()):
        market = _market(index, label)
        market["version"] = version
        if version == "v2":
            market["positionIds"] = [f"position-yes-{index}", f"position-no-{index}"]
        if index < two_sided:
            market["bestBid"] = "0.40"
            market["bestAsk"] = "0.60"
            market["liquidityNum"] = "1000"
        markets.append(market)
    prefix = "polyv2-" if version == "v2" else ""
    return parse_gamma_event(
        {
            "id": f"event-{version}",
            "slug": f"{prefix}highest-temperature-in-london-on-november-10-2026",
            "active": True,
            "closed": False,
            "markets": markets,
        }
    )


def test_select_preferred_catalogs_prefers_executable_protocol() -> None:
    v1 = _protocol_event("v1", two_sided=1)
    v2 = _protocol_event("v2", two_sided=4)

    selected = select_preferred_catalogs(
        (
            build_event_catalog(v1),
            build_event_catalog(v2),
        )
    )

    assert len(selected) == 1
    assert selected[0] is not None
    assert selected[0].ref.version == "v2"


def test_select_preferred_catalogs_keeps_v1_when_v2_has_no_book() -> None:
    v1 = _protocol_event("v1", two_sided=1)
    v2 = _protocol_event("v2", two_sided=0)

    selected = select_preferred_catalogs(
        (
            build_event_catalog(v2),
            build_event_catalog(v1),
        )
    )

    assert len(selected) == 1
    assert selected[0] is not None
    assert selected[0].ref.version == "v1"


def test_select_preferred_catalogs_does_not_switch_on_one_v2_bracket() -> None:
    v1 = _protocol_event("v1", two_sided=0)
    v2 = _protocol_event("v2", two_sided=1)

    selected = select_preferred_catalogs(
        (
            build_event_catalog(v2),
            build_event_catalog(v1),
        )
    )

    assert len(selected) == 1
    assert selected[0] is not None
    assert selected[0].ref.version == "v1"


def test_catalog_rejects_unknown_market_version() -> None:
    market = _market(0, "15°C or below")
    market["version"] = "v3"
    event = parse_gamma_event(
        {
            "id": "event-v3",
            "slug": "highest-temperature-in-london-on-november-10-2026",
            "markets": [market],
        }
    )
    catalog = build_event_catalog(event)
    assert catalog is not None
    assert catalog.markets == ()
    assert any("unsupported version" in error for error in catalog.errors)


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


def test_build_event_catalog_accepts_legacy_slug_with_end_date() -> None:
    labels = [
        "50°F or below",
        "51-52°F",
        "53-54°F",
        "55-56°F",
        "57-58°F",
        "59°F or above",
    ]
    event = parse_gamma_event(
        {
            "id": "legacy-nyc",
            "slug": "highest-temperature-in-new-york-city-on-jan-26",
            "title": "Highest temperature in NYC on Jan 26?",
            "active": True,
            "closed": True,
            "endDate": "2025-01-26T12:00:00Z",
            "negRisk": True,
            "markets": [_market(index, label) for index, label in enumerate(labels)],
        }
    )
    catalog = build_event_catalog(event)
    assert catalog is not None
    assert catalog.ref.city_slug == "nyc"
    assert catalog.ref.date == date(2025, 1, 26)
    assert catalog.station.icao == "KLGA"
    assert catalog.errors == ()
