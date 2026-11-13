from __future__ import annotations

from decimal import Decimal

import pytest

from polyweather.domain.brackets import assign_bracket, bracket_contains, parse_bracket_label
from polyweather.domain.models import BracketKind, Unit


def test_parse_upper_tail_celsius() -> None:
    bracket = parse_bracket_label("13°C or above")
    assert bracket.kind is BracketKind.UPPER_TAIL
    assert bracket.low == Decimal("12.5")
    assert bracket.high is None
    assert bracket.unit is Unit.C


def test_parse_lower_tail_fahrenheit() -> None:
    bracket = parse_bracket_label("55°F or below")
    assert bracket.kind is BracketKind.LOWER_TAIL
    assert bracket.low is None
    assert bracket.high == Decimal("55.5")
    assert bracket.unit is Unit.F


def test_parse_closed_range_fahrenheit() -> None:
    bracket = parse_bracket_label("54-55°F")
    assert bracket.kind is BracketKind.CLOSED
    assert bracket.low == Decimal("53.5")
    assert bracket.high == Decimal("55.5")
    assert bracket.width == Decimal("2")
    assert bracket.unit is Unit.F


def test_parse_closed_range_celsius_with_to() -> None:
    bracket = parse_bracket_label("12 to 13°C")
    assert bracket.kind is BracketKind.CLOSED
    assert bracket.low == Decimal("11.5")
    assert bracket.high == Decimal("13.5")
    assert bracket.width == Decimal("2")


def test_parse_closed_range_with_unicode_dash() -> None:
    bracket = parse_bracket_label("50–51 °F")
    assert bracket.kind is BracketKind.CLOSED
    assert bracket.low == Decimal("49.5")
    assert bracket.high == Decimal("51.5")
    assert bracket.unit is Unit.F


def test_parse_less_than_comparison_as_lower_tail() -> None:
    bracket = parse_bracket_label("<29°F")
    assert bracket.kind is BracketKind.LOWER_TAIL
    assert bracket.low is None
    assert bracket.high == Decimal("29.5")
    assert bracket.unit is Unit.F


def test_parse_single_value() -> None:
    bracket = parse_bracket_label("13°C")
    assert bracket.kind is BracketKind.CLOSED
    assert bracket_contains(bracket, Decimal("13"))


def test_parse_higher_and_lower_variants() -> None:
    assert parse_bracket_label("13°C or higher").kind is BracketKind.UPPER_TAIL
    assert parse_bracket_label("13°C or lower").kind is BracketKind.LOWER_TAIL
    assert parse_bracket_label("13°C or more").kind is BracketKind.UPPER_TAIL
    assert parse_bracket_label("13°C or less").kind is BracketKind.LOWER_TAIL


def test_assign_bracket_exact_boundary() -> None:
    brackets = [
        parse_bracket_label("14°C or below"),
        parse_bracket_label("15-16°C"),
        parse_bracket_label("17°C or above"),
    ]
    assert assign_bracket(Decimal("15"), brackets).label == "15-16°C"
    assert assign_bracket(Decimal("11"), brackets).label == "14°C or below"
    assert assign_bracket(Decimal("17"), brackets).label == "17°C or above"


def test_assign_bracket_uncovered() -> None:
    brackets = [parse_bracket_label("15-16°C")]
    with pytest.raises(ValueError, match="not covered"):
        assign_bracket(Decimal("20"), brackets)


def test_parse_invalid_label() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        parse_bracket_label("rain likely", default_unit=Unit.C)
