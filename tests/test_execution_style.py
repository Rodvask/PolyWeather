"""Tests for maker/taker execution-style primitives."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from polyweather.ops.execution_style import (
    Book,
    ExecutionRow,
    Quote,
    Trade,
    maker_fill,
    markout_bps,
    quote_at_or_before,
    summarize_execution,
    taker_entry,
    window_bounds,
)

START = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)


def _book(asks: tuple[tuple[float, float], ...]) -> Book:
    return Book(
        token_id="token",
        ts=START,
        bid=0.40,
        ask=0.44,
        bid_size=100.0,
        ask_size=100.0,
        asks=asks,
    )


def test_taker_entry_walks_ask_depth_for_full_size() -> None:
    fill = taker_entry(_book(((0.40, 5.0), (0.50, 5.0))), shares=10.0)
    assert fill is not None
    assert fill.shares == 10.0
    assert fill.average_price == pytest.approx(0.45)
    assert fill.levels == 2
    assert fill.fee == pytest.approx(0.1225)
    assert fill.fee_per_share == pytest.approx(0.01225)


def test_taker_entry_uses_deeper_levels_when_top_is_thin() -> None:
    fill = taker_entry(_book(((0.40, 1.0), (0.50, 4.0))), shares=5.0)
    assert fill is not None
    assert fill.average_price == pytest.approx(0.48)
    assert fill.levels == 2


def test_taker_entry_rejects_partial_depth() -> None:
    assert taker_entry(_book(((0.40, 4.0), (0.50, 1.0))), shares=10.0) is None


def test_maker_fill_on_quote_cross() -> None:
    fill = maker_fill(
        limit=0.40,
        shares=5.0,
        start=START,
        until=START + timedelta(minutes=60),
        quotes=[Quote(START + timedelta(seconds=30), 0.38, 0.39)],
        trades=[],
    )
    assert fill is not None
    assert fill.price == 0.40
    assert fill.ts == START + timedelta(seconds=30)


def test_maker_fill_accumulates_sell_trades_and_ignores_buys() -> None:
    fill = maker_fill(
        limit=0.40,
        shares=5.0,
        start=START,
        until=START + timedelta(minutes=60),
        quotes=[],
        trades=[
            Trade(START + timedelta(seconds=10), 0.41, 5.0, "SELL"),
            Trade(START + timedelta(seconds=20), 0.40, 2.0, "SELL"),
            Trade(START + timedelta(seconds=30), 0.39, 1.0, "BUY"),
            Trade(START + timedelta(seconds=40), 0.40, 3.0, "SELL"),
        ],
    )
    assert fill is not None
    assert fill.ts == START + timedelta(seconds=40)
    assert fill.shares == 5.0


def test_maker_fill_requires_full_size_before_window() -> None:
    assert (
        maker_fill(
            limit=0.40,
            shares=5.0,
            start=START,
            until=START + timedelta(minutes=60),
            quotes=[],
            trades=[Trade(START + timedelta(seconds=10), 0.40, 4.0, "SELL")],
        )
        is None
    )


def test_markout_charges_exit_fee_and_reports_gross_mid() -> None:
    net_bps, gross_bps = markout_bps(
        entry_price=0.40,
        entry_fee_per_share=0.0,
        exit_quote=Quote(START + timedelta(minutes=60), 0.42, 0.44),
    )
    exit_fee = 0.05 * 0.42 * 0.58
    assert net_bps == pytest.approx((0.42 - 0.40 - exit_fee) / 0.40 * 10000)
    assert gross_bps == pytest.approx((0.43 - 0.40) / 0.40 * 10000)


def _row(
    *,
    token: str = "token",
    spread: float = 0.02,
    maker_filled: bool = True,
    taker_net: float | None = 100.0,
    maker_net: float | None = 150.0,
    taker_slippage: float = 0.0,
    horizon: int = 60,
) -> ExecutionRow:
    return ExecutionRow(
        token_id=token,
        book_ts=START,
        horizon_minutes=horizon,
        spread=spread,
        taker_entry=0.44,
        taker_fee_per_share=0.01232,
        taker_slippage=taker_slippage,
        maker_filled=maker_filled,
        maker_entry=0.42 if maker_filled else None,
        maker_time_to_fill_s=60.0 if maker_filled else None,
        taker_net_bps=taker_net,
        maker_net_bps=maker_net if maker_filled else None,
    )


def _horizon(summary: dict[str, object], minutes: int = 60) -> dict[str, object]:
    return summary["by_horizon"][str(minutes)]  # type: ignore[index]


def test_summary_pairs_maker_and_taker_at_same_exit() -> None:
    summary = summarize_execution([_row(), _row(token="other", maker_net=100.0)])
    assert summary["observable_rows"] == 2
    assert summary["observable_books"] == 2
    assert summary["tokens"] == 2
    values = _horizon(summary)
    taker = values["taker"]  # type: ignore[index]
    maker = values["maker"]  # type: ignore[index]
    assert taker["fill_rate"] == 1.0
    assert maker["fill_rate"] == 1.0
    assert maker["mean_time_to_fill_s"] == 60.0
    paired = values["paired"]  # type: ignore[index]
    assert paired["n"] == 2
    assert paired["mean_maker_minus_taker_bps"] == pytest.approx(25.0)
    assert paired["positive_delta_rate"] == 0.5


def test_summary_uses_selected_denominator_and_actual_fee() -> None:
    summary = summarize_execution(
        [_row()],
        selected_books=4,
        fee_rate=0.02,
    )
    assert summary["observable_books"] == 1
    assert summary["selected_books"] == 4
    values = _horizon(summary)
    taker = values["taker"]  # type: ignore[index]
    maker = values["maker"]  # type: ignore[index]
    assert taker["fill_rate"] == 0.25
    assert maker["fill_rate"] == 0.25
    assert taker["fee_rate"] == 0.02
    assert maker["fee_rate"] == 0.0


def test_summary_rejects_selected_smaller_than_rows() -> None:
    with pytest.raises(ValueError):
        summarize_execution([_row()], selected_books=0)


def test_summary_groups_by_horizon_without_duplicating_books() -> None:
    summary = summarize_execution(
        [
            _row(horizon=1, taker_net=-100.0, maker_net=-50.0),
            _row(horizon=5, taker_net=-200.0, maker_net=-100.0),
            _row(horizon=60, taker_net=-300.0, maker_net=-150.0),
        ],
    )
    assert summary["horizons_minutes"] == [1, 5, 60]
    assert summary["observable_books"] == 1
    assert set(summary["by_horizon"]) == {"1", "5", "60"}  # type: ignore[arg-type]
    for minutes in (1, 5, 60):
        values = _horizon(summary, minutes)
        assert values["books"] == 1
        assert values["paired"]["n"] == 1  # type: ignore[index]


def test_summary_reports_taker_sweeps() -> None:
    summary = summarize_execution(
        [
            _row(taker_slippage=0.0),
            _row(token="other", taker_slippage=0.02),
        ],
    )
    values = _horizon(summary)
    taker = values["taker"]  # type: ignore[index]
    assert taker["mean_entry_slippage"] == pytest.approx(0.01)
    assert taker["swept_entries"] == 1
    assert values["maker"]["swept_entries"] == 0  # type: ignore[index]


def test_summary_keeps_unfilled_maker_out_of_markouts() -> None:
    summary = summarize_execution([_row(maker_filled=False), _row(token="other")])
    values = _horizon(summary)
    maker = values["maker"]  # type: ignore[index]
    assert maker["fills"] == 1
    assert maker["fill_rate"] == 0.5
    assert maker["markout_n"] == 1
    assert values["paired"]["n"] == 1  # type: ignore[index]


def test_summary_buckets_spread_and_preserves_none() -> None:
    summary = summarize_execution(
        [
            _row(spread=0.01, taker_net=None),
            _row(spread=0.02),
            _row(spread=0.05, token="other"),
        ]
    )
    values = _horizon(summary)
    assert set(values["by_spread"]) == {"<=0.01", "0.01-0.03", ">0.03"}  # type: ignore[arg-type]
    tight = values["by_spread"]["<=0.01"]  # type: ignore[index]
    assert tight["taker"]["markout_n"] == 0
    assert tight["taker"]["mean_net_bps"] is None
    assert tight["maker_fill_rate"] == 1.0


def test_quote_at_or_before_enforces_gap_and_earliest() -> None:
    quotes = [
        Quote(START, 0.40, 0.44),
        Quote(START + timedelta(minutes=5), 0.41, 0.43),
    ]
    times = [quote.ts for quote in quotes]
    target = START + timedelta(minutes=8)
    picked = quote_at_or_before(
        quotes,
        target=target,
        earliest=START,
        max_gap_seconds=300,
        times=times,
    )
    assert picked is not None
    assert picked.ts == START + timedelta(minutes=5)
    assert (
        quote_at_or_before(
            quotes,
            target=target,
            earliest=START,
            max_gap_seconds=120,
            times=times,
        )
        is None
    )
    assert (
        quote_at_or_before(
            quotes,
            target=target,
            earliest=START + timedelta(minutes=6),
            max_gap_seconds=300,
            times=times,
        )
        is None
    )


def test_window_bounds_are_half_open() -> None:
    rows = [
        Quote(START, 0.40, 0.44),
        Quote(START + timedelta(minutes=1), 0.41, 0.43),
        Quote(START + timedelta(minutes=2), 0.42, 0.42),
    ]
    start, end = window_bounds(
        rows,
        start=START,
        until=START + timedelta(minutes=2),
    )
    assert (start, end) == (1, 3)
