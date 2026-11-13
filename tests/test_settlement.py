from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from polyweather.domain.brackets import assign_bracket, bracket_contains, parse_bracket_label
from polyweather.domain.models import (
    MetarObservation,
    ReportType,
    SettlementSource,
    SettlementSpec,
    SettlementStatistic,
    Unit,
    Venue,
)
from polyweather.domain.settlement import (
    convert_c_to_f,
    convert_temperature,
    day_bounds_utc,
    metar_utc_datetime,
    parse_metar,
    round_half_up,
    settlement_value,
    temperature_for_unit,
)

KLGA = "METAR KLGA 092351Z 30017G28KT 10SM FEW060 13/03 A2994 RMK AO2 SLP137 T01280028 10150 20128"


def test_parse_t_group_and_metadata() -> None:
    parsed = parse_metar(KLGA)
    assert parsed.station_icao == "KLGA"
    assert parsed.report_type is ReportType.ROUTINE
    assert parsed.is_correction is False
    assert (parsed.day, parsed.hour, parsed.minute) == (9, 23, 51)
    assert parsed.temp_c == Decimal("12.8")
    assert parsed.dewpoint_c == Decimal("2.8")
    assert parsed.qnh_hpa is None  # US METAR uses A2994, not Q1013


def test_parse_qnh_when_present() -> None:
    parsed = parse_metar("METAR EGLC 092350Z AUTO 25008KT 9999 NCD 07/06 Q1013")
    assert parsed.qnh_hpa == Decimal("1013")


def test_body_temperature_fallback_for_auto_station() -> None:
    parsed = parse_metar("METAR EGLC 092350Z AUTO 25008KT 9999 NCD 07/06 Q1013")
    assert parsed.station_icao == "EGLC"
    assert parsed.temp_c == Decimal("7")
    assert parsed.dewpoint_c == Decimal("6")


def test_negative_t_group() -> None:
    parsed = parse_metar("METAR UUWW 092330Z 20003MPS 9999 BKN020 01/M02 Q1018 T10171022")
    assert parsed.temp_c == Decimal("-1.7")
    assert parsed.dewpoint_c == Decimal("-2.2")


def test_negative_body_temperature() -> None:
    parsed = parse_metar("METAR CYYZ 092300Z 30010KT 15SM FEW040 M11/M17 A3001")
    assert parsed.temp_c == Decimal("-11")
    assert parsed.dewpoint_c == Decimal("-17")


def test_speci_is_excluded_from_routine_classification() -> None:
    parsed = parse_metar("SPECI KLGA 091200Z 30010KT 10SM 16/10 A2990")
    assert parsed.report_type is ReportType.SPECI
    assert parsed.temp_c == Decimal("16")


def test_correction_is_flagged() -> None:
    parsed = parse_metar("METAR COR KLGA 091200Z 30010KT 10SM 16/10 A2990")
    assert parsed.is_correction is True
    assert parsed.report_type is ReportType.ROUTINE


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("13.9"), Decimal("14")),
        (Decimal("16.5"), Decimal("17")),
        (Decimal("-8.5"), Decimal("-8")),
        (Decimal("-8.6"), Decimal("-9")),
        (Decimal("12.0"), Decimal("12")),
    ],
)
def test_round_half_up(value: Decimal, expected: Decimal) -> None:
    assert round_half_up(value) == expected


def test_temperature_conversion() -> None:
    assert convert_c_to_f(Decimal("15.0")) == Decimal("59.0")
    assert convert_c_to_f(Decimal("18.3")) == Decimal("64.94")
    assert temperature_for_unit(Decimal("18.3"), Unit.F) == Decimal("64.94")
    assert temperature_for_unit(Decimal("18.3"), Unit.C) == Decimal("18.3")
    assert convert_temperature(Decimal("12.8"), Unit.C, Unit.F) == Decimal("55.04")
    assert convert_temperature(Decimal("55.04"), Unit.F, Unit.C) == Decimal("12.8")
    assert convert_temperature(Decimal("12.8"), Unit.C, Unit.C) == Decimal("12.8")


def test_fahrenheit_bracket_accepts_celsius_settlement_label() -> None:
    bracket = parse_bracket_label("55°F or below")
    assert bracket_contains(
        bracket,
        convert_temperature(Decimal("12.8"), Unit.C, Unit.F),
    )
    assert not bracket_contains(
        bracket,
        convert_temperature(Decimal("13.1"), Unit.C, Unit.F),
    )


def test_metar_datetime_uses_local_day() -> None:
    parsed = parse_metar(KLGA)
    resolved = metar_utc_datetime(parsed, date(2026, 11, 9), "America/New_York")
    assert resolved == datetime(2026, 11, 9, 23, 51, tzinfo=UTC)


def test_day_bounds_nyc_dst() -> None:
    start, end = day_bounds_utc(date(2026, 11, 9), "America/New_York")
    assert start == datetime(2026, 11, 9, 5, 0, tzinfo=UTC)
    assert end == datetime(2026, 11, 10, 5, 0, tzinfo=UTC)


def _spec(unit: Unit = Unit.C) -> SettlementSpec:
    return SettlementSpec(
        venue=Venue.POLYMARKET_GLOBAL,
        market_id="test-market",
        station_id="polymarket_global:KLGA",
        date_local=date(2026, 11, 9),
        timezone="America/New_York",
        source=SettlementSource.METAR_ROUTINE,
        statistic=SettlementStatistic.HIGHEST,
        unit=unit,
        bracket_width=Decimal("2") if unit is Unit.F else Decimal("1"),
    )


def _obs(temp_c: str, report_type: ReportType = ReportType.ROUTINE) -> MetarObservation:
    return MetarObservation(
        raw="test",
        station_icao="KLGA",
        report_type=report_type,
        observed_at_utc=None,
        temp_c=Decimal(temp_c),
        dewpoint_c=None,
    )


def test_settlement_uses_routine_only_and_max() -> None:
    result = settlement_value(
        _spec(),
        [_obs("12.0"), _obs("15.0"), _obs("25.0", ReportType.SPECI)],
    )
    assert result.value == Decimal("15")
    assert result.report_count == 3
    assert result.routine_report_count == 2


def test_settlement_uses_min_for_lowest() -> None:
    result = settlement_value(
        replace(_spec(), statistic=SettlementStatistic.LOWEST),
        [_obs("12.0"), _obs("15.0"), _obs("5.0", ReportType.SPECI)],
    )
    assert result.value == Decimal("12")
    assert result.report_count == 3
    assert result.routine_report_count == 2


def test_settlement_converts_to_fahrenheit_before_rounding() -> None:
    result = settlement_value(_spec(Unit.F), [_obs("15.0")])
    assert result.value == Decimal("59")


def test_settlement_assigns_bracket_when_provided() -> None:
    brackets = [
        parse_bracket_label("14°C or below"),
        parse_bracket_label("15-16°C"),
        parse_bracket_label("17°C or above"),
    ]
    result = settlement_value(_spec(), [_obs("15.0")], brackets)
    assert result.bracket == "15-16°C"


def test_settlement_without_routine_reports_fails() -> None:
    with pytest.raises(ValueError, match="no routine METAR"):
        settlement_value(_spec(), [_obs("15.0", ReportType.SPECI)])


def test_assign_bracket_rejects_overlap() -> None:
    with pytest.raises(ValueError, match="multiple brackets"):
        assign_bracket(
            Decimal("12"),
            [
                parse_bracket_label("12°C or below"),
                parse_bracket_label("12-13°C"),
            ],
        )
