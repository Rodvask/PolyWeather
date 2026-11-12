from __future__ import annotations

from decimal import Decimal

from scripts.liquidity_report import _summarize


def test_summarize_splits_two_sided_one_sided_and_empty_books() -> None:
    stats = _summarize(
        [
            (Decimal("0.40"), Decimal("0.42"), Decimal("10"), Decimal("20")),
            (Decimal("0.50"), None, Decimal("5"), None),
            (None, None, None, None),
        ],
    )

    assert stats.books == 3
    assert stats.two_sided == 1
    assert stats.one_sided == 1
    assert stats.empty == 1
    assert stats.spread_median_c == 2.0
    assert stats.spread_p90_c == 2.0
    assert stats.depth_median == 30.0


def test_p90_uses_nearest_rank_for_two_books() -> None:
    stats = _summarize(
        [
            (Decimal("0.40"), Decimal("0.42"), Decimal("10"), Decimal("20")),
            (Decimal("0.50"), Decimal("0.60"), Decimal("10"), Decimal("20")),
        ],
    )

    assert stats.spread_median_c == 6.0
    assert stats.spread_p90_c == 10.0


def test_summarize_returns_none_for_no_two_sided_books() -> None:
    stats = _summarize([(None, Decimal("0.42"), None, Decimal("20"))])

    assert stats.two_sided == 0
    assert stats.spread_median_c is None
    assert stats.spread_p90_c is None
    assert stats.depth_median is None
