"""Tests for post-fill markout aggregation."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from polyweather.ops.markouts import MarkoutRow, summarize_markouts

ENTRY = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)


def _row(
    *,
    decision: int = 1,
    station: str = "KLAX",
    horizon: int = 5,
    fill: str = "0.10",
    fee: str = "0.01",
    bid: str | None = "0.12",
    ask: str | None = "0.14",
    entry_best_ask: str | None = None,
    lag_seconds: int = 10,
) -> MarkoutRow:
    return MarkoutRow(
        decision_id=decision,
        run_id=1,
        station_id=station,
        target_date=date(2026, 11, 10),
        horizon_minutes=horizon,
        fill_price=Decimal(fill),
        fee_per_share=Decimal(fee),
        entry_at=ENTRY,
        quote_at=ENTRY + timedelta(seconds=lag_seconds),
        bid=Decimal(bid) if bid is not None else None,
        ask=Decimal(ask) if ask is not None else None,
        entry_best_ask=(
            Decimal(entry_best_ask) if entry_best_ask is not None else None
        ),
    )


def test_markout_uses_mid_and_executable_bid_after_fee() -> None:
    row = _row()
    assert row.mid() == Decimal("0.13")
    assert row.gross_mid() == Decimal("0.03")
    assert row.net_bid() == Decimal("0.01")
    assert row.return_bps() == Decimal("1000")


def test_summary_separates_mid_and_bid_coverage() -> None:
    rows = [
        _row(decision=1),
        _row(decision=2, fill="0.20", fee="0.02", bid="0.18", ask="0.20", lag_seconds=20),
        _row(decision=3, fill="0.20", fee="0.02", bid="0.21", ask=None, lag_seconds=30),
    ]
    summary = summarize_markouts(rows)
    horizon = summary["by_horizon"]["5"]  # type: ignore[index]
    assert horizon["n"] == 3
    assert horizon["mid_n"] == 2
    assert horizon["bid_n"] == 3
    assert horizon["mean_gross_mid"] == 0.01
    assert horizon["median_gross_mid"] == 0.01
    assert horizon["mean_net_bid"] == pytest.approx(-0.04 / 3)
    assert horizon["median_net_bid"] == -0.01
    assert horizon["mean_return_bps"] == -500.0
    assert horizon["win_rate"] == 1 / 3
    assert horizon["avg_quote_lag_s"] == 20.0


def test_groups_by_horizon_and_station() -> None:
    rows = [
        _row(decision=1, horizon=1, station="KLAX"),
        _row(decision=1, horizon=5, station="KLAX"),
        _row(decision=2, horizon=5, station="KMIA"),
    ]
    summary = summarize_markouts(rows)
    assert set(summary["by_horizon"]) == {"1", "5"}  # type: ignore[arg-type]
    assert summary["decisions"] == 2
    assert summary["markout_rows"] == 3
    assert set(summary["by_station"]["KLAX"]) == {"1", "5"}  # type: ignore[index]
    assert summary["by_station"]["KLAX"]["5"]["n"] == 1  # type: ignore[index]


def test_missing_bid_has_no_net_markout() -> None:
    row = _row(bid=None, ask=None)
    assert row.mid() is None
    assert row.net_bid() is None
    assert row.return_bps() is None
    horizon = summarize_markouts([row])["by_horizon"]["5"]  # type: ignore[index]
    assert horizon["bid_n"] == 0
    assert horizon["mean_net_bid"] is None
    assert horizon["win_rate"] is None


def test_entry_slippage_separates_sweep_from_markout() -> None:
    row = _row(fill="0.6593487", entry_best_ask="0.44")
    assert row.entry_slippage() == Decimal("0.2193487")
    horizon = summarize_markouts([row])["by_horizon"]["5"]  # type: ignore[index]
    assert horizon["slippage_n"] == 1
    assert horizon["mean_entry_slippage"] == pytest.approx(0.2193487)
    assert horizon["max_entry_slippage"] == pytest.approx(0.2193487)
    assert horizon["swept_entry_n"] == 1


def test_entry_slippage_is_absent_without_entry_ask() -> None:
    row = _row()
    assert row.entry_slippage() is None
    horizon = summarize_markouts([row])["by_horizon"]["5"]  # type: ignore[index]
    assert horizon["slippage_n"] == 0
    assert horizon["mean_entry_slippage"] is None
    assert horizon["swept_entry_n"] == 0
