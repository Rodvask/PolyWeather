from __future__ import annotations

import pytest

from polyweather.models.economics import paper_fill_asks, select_trade, summarize_trades


def test_select_trade_uses_best_net_edge_and_charges_costs() -> None:
    trade = select_trade(
        {"a": 0.8, "b": 0.6},
        {"a": 0.7, "b": 0.5},
        "a",
        min_edge=0.05,
        spread=0.01,
        fee_rate=0.05,
    )
    assert trade is not None
    assert trade.bracket == "a"
    assert trade.fill == 0.71
    assert trade.fee == pytest.approx(0.05 * 0.71 * 0.29)
    assert trade.won is True
    assert trade.pnl == pytest.approx(1.0 - trade.cost)
    assert trade.cost == trade.fill + trade.fee


def test_select_trade_returns_none_below_net_edge() -> None:
    assert (
        select_trade(
            {"a": 0.75},
            {"a": 0.7},
            "a",
            min_edge=0.05,
            spread=0.01,
            fee_rate=0.05,
        )
        is None
    )


def test_select_trade_rounds_fill_up_to_cent() -> None:
    trade = select_trade(
        {"a": 0.8},
        {"a": 0.705},
        "a",
        min_edge=0.05,
        spread=0.01,
        fee_rate=0.05,
    )
    assert trade is not None
    assert trade.fill == 0.72


def test_select_trade_returns_loss_when_outcome_differs() -> None:
    trade = select_trade(
        {"a": 0.8},
        {"a": 0.7},
        "b",
        min_edge=0.05,
        spread=0.01,
        fee_rate=0.05,
    )
    assert trade is not None
    assert trade.won is False
    assert trade.pnl == pytest.approx(-trade.cost)


def test_paper_fill_walks_asks_and_charges_fee() -> None:
    fill = paper_fill_asks(
        [(0.52, 20.0), (0.51, 10.0)],
        max_shares=15.0,
        max_price=0.52,
        fee_rate=0.05,
        min_order_size=5.0,
    )
    assert fill is not None
    assert fill.shares == 15.0
    assert fill.notional == pytest.approx(10 * 0.51 + 5 * 0.52)
    assert fill.average_price == pytest.approx(fill.notional / fill.shares)
    assert fill.fee == pytest.approx(0.05 * (10 * 0.51 * 0.49 + 5 * 0.52 * 0.48))
    assert fill.levels == 2
    assert [level.price for level in fill.fills] == [0.51, 0.52]
    assert [level.shares for level in fill.fills] == [10.0, 5.0]
    assert sum(level.notional for level in fill.fills) == pytest.approx(fill.notional)
    assert sum(level.fee for level in fill.fills) == pytest.approx(fill.fee)
    assert fill.cost == pytest.approx(fill.notional + fill.fee)


def test_paper_fill_rejects_size_and_price_limits() -> None:
    asks = [(0.51, 10.0)]
    assert (
        paper_fill_asks(
            asks,
            max_shares=15.0,
            max_price=0.50,
            fee_rate=0.05,
            min_order_size=5.0,
        )
        is None
    )
    assert (
        paper_fill_asks(
            asks,
            max_shares=4.0,
            max_price=0.51,
            fee_rate=0.05,
            min_order_size=5.0,
        )
        is None
    )


def test_summarize_trades() -> None:
    trade = select_trade(
        {"a": 0.8},
        {"a": 0.7},
        "a",
        min_edge=0.05,
        spread=0.01,
        fee_rate=0.05,
    )
    assert trade is not None
    summary = summarize_trades([trade])
    assert summary["trades"] == 1
    assert summary["wins"] == 1
    assert summary["roi"] == pytest.approx(trade.pnl / trade.cost)
