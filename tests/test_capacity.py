from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from polyweather.ops.capacity import CapacityBook, depth_at_price, summarize_capacity

START = datetime(2026, 11, 10, 12, tzinfo=UTC)


def _book(
    *,
    token_id: str,
    offset_s: int,
    best_ask: float | None,
    top_depth: float,
    asks: tuple[tuple[float, float], ...],
) -> CapacityBook:
    return CapacityBook(
        token_id=token_id,
        observed_at=START + timedelta(seconds=offset_s),
        station="KLAX",
        kind="highest",
        version="v1",
        best_ask=best_ask,
        top_depth=top_depth,
        asks=asks,
    )


def test_depth_at_price_ignores_above_limit_and_bad_levels() -> None:
    depth, levels = depth_at_price(
        ((0.5, 20.0), (0.4, 10.0), (0.6, 99.0), (0.0, 50.0), (0.3, 0.0)),
        max_price=0.5,
    )

    assert depth == pytest.approx(30.0)
    assert levels == 2


def test_capacity_summary_counts_thresholds_and_token_gaps() -> None:
    books = [
        _book(
            token_id="a",
            offset_s=0,
            best_ask=0.4,
            top_depth=10.0,
            asks=((0.4, 10.0), (0.41, 20.0), (0.5, 99.0)),
        ),
        _book(
            token_id="a",
            offset_s=60,
            best_ask=0.4,
            top_depth=10.0,
            asks=((0.4, 10.0), (0.5, 99.0)),
        ),
        _book(token_id="b", offset_s=0, best_ask=None, top_depth=0.0, asks=()),
        _book(
            token_id="c",
            offset_s=0,
            best_ask=0.995,
            top_depth=50.0,
            asks=((0.995, 50.0),),
        ),
        _book(
            token_id="c",
            offset_s=120,
            best_ask=0.9,
            top_depth=100.0,
            asks=((0.9, 100.0),),
        ),
    ]

    summary = summarize_capacity(books, max_price=0.99, min_order_size=5.0)
    overall = summary["overall"]

    assert overall["books"] == 5
    assert overall["tokens"] == 3
    assert overall["priced_books"] == 4
    assert overall["no_ask_books"] == 1
    assert overall["capacity_p50"] == pytest.approx(30.0)
    assert overall["capacity_p90"] == pytest.approx(100.0)
    assert overall["capacity_p95"] == pytest.approx(100.0)
    assert overall["capacity_max"] == pytest.approx(100.0)
    assert overall["limit_p50"] == pytest.approx(0.92)
    assert overall["limit_p95"] == pytest.approx(0.99)
    assert overall["top_depth_p50"] == pytest.approx(50.0)
    assert overall["top_depth_p95"] == pytest.approx(100.0)
    assert overall["levels_p50"] == pytest.approx(1.0)
    assert overall["thresholds"] == {"5": 3, "10": 3, "25": 2, "50": 1, "100": 1}
    assert overall["min_order_books"] == 3
    gaps = overall["rest_book_gaps"]
    assert gaps["n_gaps"] == 2
    assert gaps["p50_s"] == pytest.approx(60.0)
    assert gaps["p95_s"] == pytest.approx(120.0)
    assert gaps["max_s"] == pytest.approx(120.0)
    assert gaps["gt_5s"] == 2
    assert gaps["gt_120s"] == 0
    assert summary["by_station"]["KLAX"]["books"] == 5
    assert summary["by_kind"]["highest"]["books"] == 5


def test_capacity_summary_validates_inputs() -> None:
    with pytest.raises(ValueError, match="max_price"):
        summarize_capacity([], max_price=0.0)
    with pytest.raises(ValueError, match="min_order_size"):
        summarize_capacity([], max_price=0.99, min_order_size=0.0)
    with pytest.raises(ValueError, match="max_price"):
        depth_at_price([], max_price=1.1)
