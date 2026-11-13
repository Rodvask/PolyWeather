"""Bracket parsing and assignment for Polymarket temperature ladders."""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal

from polyweather.domain.models import Bracket, BracketKind, Unit

_NUM = r"-?\d+(?:\.\d+)?"
_TAIL_RE = re.compile(
    rf"^(?P<value>{_NUM})\s+(?:OR|AND)\s+(?P<dir>ABOVE|HIGHER|GREATER|MORE|BELOW|LOWER|LESS)$"
)
_CLOSED_RE = re.compile(rf"^(?P<low>{_NUM})\s*(?:-|TO)\s*(?P<high>{_NUM})$")
_SINGLE_RE = re.compile(rf"^(?P<value>{_NUM})$")
_COMPARISON_RE = re.compile(rf"^(?P<op>[<>≤≥])\s*(?P<value>{_NUM})$")
_DASHES = str.maketrans({"–": "-", "—": "-", "−": "-"})


def bracket_unit_hint(text: str) -> Unit | None:
    """Return the unit explicitly written in a bracket label, if any."""
    if re.search(r"°?\s*F\b", text, flags=re.IGNORECASE):
        return Unit.F
    if re.search(r"°?\s*C\b", text, flags=re.IGNORECASE):
        return Unit.C
    return None


def _infer_unit(text: str, default_unit: Unit | None) -> Unit:
    explicit = bracket_unit_hint(text)
    if explicit is not None:
        return explicit
    if default_unit is None:
        raise ValueError(f"cannot infer unit from bracket label: {text!r}")
    return default_unit


def _strip_unit(text: str) -> str:
    cleaned = text.translate(_DASHES)
    cleaned = cleaned.replace("°", " ").replace("º", " ")
    cleaned = re.sub(r"\b[CF]\b", " ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip().upper()


def parse_bracket_label(label: str, default_unit: Unit | None = None) -> Bracket:
    """Parse labels such as '13°C or above', '54-55°F', '55°F or below'."""
    if not label or not label.strip():
        raise ValueError("empty bracket label")

    unit = _infer_unit(label, default_unit)
    text = _strip_unit(label)

    tail = _TAIL_RE.match(text)
    if tail:
        value = Decimal(tail.group("value"))
        direction = tail.group("dir")
        if direction in {"ABOVE", "HIGHER", "GREATER", "MORE"}:
            return Bracket(
                label=label,
                kind=BracketKind.UPPER_TAIL,
                low=value - Decimal("0.5"),
                high=None,
                unit=unit,
            )
        return Bracket(
            label=label,
            kind=BracketKind.LOWER_TAIL,
            low=None,
            high=value + Decimal("0.5"),
            unit=unit,
        )

    comparison = _COMPARISON_RE.match(text)
    if comparison:
        value = Decimal(comparison.group("value"))
        # Market labels such as ``<29°F`` mean the tail ending at 29.5,
        # matching ``29°F or below`` and keeping the ladder contiguous.
        if comparison.group("op") in {"<", "≤"}:
            return Bracket(
                label=label,
                kind=BracketKind.LOWER_TAIL,
                low=None,
                high=value + Decimal("0.5"),
                unit=unit,
            )
        return Bracket(
            label=label,
            kind=BracketKind.UPPER_TAIL,
            low=value - Decimal("0.5"),
            high=None,
            unit=unit,
        )

    closed = _CLOSED_RE.match(text)
    if closed:
        low = Decimal(closed.group("low"))
        high = Decimal(closed.group("high"))
        if high < low:
            low, high = high, low
        return Bracket(
            label=label,
            kind=BracketKind.CLOSED,
            low=low - Decimal("0.5"),
            high=high + Decimal("0.5"),
            unit=unit,
            width=high - low + Decimal(1),
        )

    single = _SINGLE_RE.match(text)
    if single:
        value = Decimal(single.group("value"))
        return Bracket(
            label=label,
            kind=BracketKind.CLOSED,
            low=value - Decimal("0.5"),
            high=value + Decimal("0.5"),
            unit=unit,
            width=Decimal(1),
        )

    raise ValueError(f"unsupported bracket label: {label!r}")


def bracket_contains(bracket: Bracket, value: Decimal) -> bool:
    if bracket.kind is BracketKind.LOWER_TAIL:
        return bracket.high is not None and value < bracket.high
    if bracket.kind is BracketKind.UPPER_TAIL:
        return bracket.low is not None and value >= bracket.low
    return (
        bracket.low is not None and bracket.high is not None and bracket.low <= value < bracket.high
    )


def assign_bracket(value: Decimal, brackets: Iterable[Bracket]) -> Bracket:
    matches = [bracket for bracket in brackets if bracket_contains(bracket, value)]
    if not matches:
        raise ValueError(f"value {value} is not covered by any bracket")
    if len(matches) > 1:
        labels = ", ".join(bracket.label for bracket in matches)
        raise ValueError(f"value {value} matches multiple brackets: {labels}")
    return matches[0]
