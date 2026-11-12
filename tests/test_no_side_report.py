from __future__ import annotations

from decimal import Decimal

import pytest

from scripts.no_side_report import is_point_in_time, no_edge, yes_book_is_two_sided


def test_no_edge_uses_complement_and_fee() -> None:
    edge = no_edge(
        probability_ucb=Decimal("0.50"),
        yes_bid=Decimal("0.60"),
        fee_rate=Decimal("0.05"),
    )

    assert edge == Decimal("0.088")


def test_no_edge_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        no_edge(probability_ucb=Decimal("1.1"), yes_bid=Decimal("0.6"), fee_rate=Decimal("0.05"))
    with pytest.raises(ValueError):
        no_edge(probability_ucb=Decimal("0.5"), yes_bid=Decimal("-0.1"), fee_rate=Decimal("0.05"))
    with pytest.raises(ValueError):
        no_edge(probability_ucb=Decimal("0.5"), yes_bid=Decimal("0.6"), fee_rate=Decimal("1"))


def test_is_point_in_time_rejects_after_cutoff() -> None:
    from datetime import UTC, datetime

    cutoff = datetime(2026, 11, 10, 23, 0, tzinfo=UTC)
    assert is_point_in_time(as_of=cutoff, cutoff=cutoff)
    assert is_point_in_time(
        as_of=datetime(2026, 11, 10, 22, 59, tzinfo=UTC),
        cutoff=cutoff,
    )
    assert not is_point_in_time(
        as_of=datetime(2026, 11, 10, 23, 1, tzinfo=UTC),
        cutoff=cutoff,
    )


def test_yes_book_requires_both_sides_and_no_cross() -> None:
    assert yes_book_is_two_sided(Decimal("0.40"), Decimal("0.42"))
    assert not yes_book_is_two_sided(Decimal("0.40"), None)
    assert not yes_book_is_two_sided(None, Decimal("0.42"))
    assert not yes_book_is_two_sided(Decimal("0.42"), Decimal("0.40"))
