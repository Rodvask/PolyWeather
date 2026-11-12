from __future__ import annotations

from datetime import date, timedelta

import pytest

from polyweather.models.economics import (
    Trade,
    cluster_bootstrap_pnl,
    daily_pnl,
    invert_trade,
    max_drawdown,
    paper_fill_asks,
    select_trade,
    stress_walk_forward,
    summarize_trades,
    walk_forward_bankroll,
)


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


def _trade(pnl: float, *, fill: float = 0.7) -> Trade:
    return Trade(
        bracket="a",
        model_probability=0.8,
        market_probability=0.7,
        fill=fill,
        fee=0.0,
        pnl=pnl,
        won=pnl > 0,
    )


def test_max_drawdown_is_peak_to_trough() -> None:
    assert max_drawdown([1.0, -2.0, 3.0]) == 2.0
    assert max_drawdown([-1.0, -2.0]) == 3.0
    assert max_drawdown([]) == 0.0


def test_drawdown_aggregates_same_date_trades() -> None:
    day_one = date(2026, 11, 10)
    day_two = date(2026, 11, 11)
    rows = [
        (day_one, _trade(1.0)),
        (day_one, _trade(-2.0)),
        (day_two, _trade(3.0)),
    ]
    daily = daily_pnl(rows)

    assert daily == {day_one: -1.0, day_two: 3.0}
    assert max_drawdown(daily[day] for day in sorted(daily)) == 1.0


def test_walk_forward_equal_weights_same_date_trades() -> None:
    target = date(2026, 11, 10)
    rows = [
        (target, _trade(0.5, fill=0.5)),
        (target, _trade(-0.5, fill=0.5)),
    ]

    summary = walk_forward_bankroll(rows, bankroll=100.0, daily_fraction=0.2)

    assert summary.days == 1
    assert summary.trades == 2
    assert summary.wins == 1
    assert summary.final_bankroll == pytest.approx(100.0)
    assert summary.total_pnl == pytest.approx(0.0)
    assert summary.max_drawdown == pytest.approx(0.0)


def test_walk_forward_compounds_prior_date_pnl() -> None:
    day_one = date(2026, 11, 10)
    day_two = date(2026, 11, 11)
    rows = [
        (day_one, _trade(1.0, fill=1.0)),
        (day_two, _trade(-1.0, fill=1.0)),
    ]

    summary = walk_forward_bankroll(rows, bankroll=100.0, daily_fraction=0.5)

    assert summary.days == 2
    assert summary.final_bankroll == pytest.approx(75.0)
    assert summary.total_pnl == pytest.approx(-25.0)
    assert summary.max_drawdown == pytest.approx(75.0)
    assert summary.max_drawdown_fraction == pytest.approx(0.5)
    assert summary.sharpe is None


def test_walk_forward_sharpe_requires_thirty_days() -> None:
    def rows_for(days: int) -> list[tuple[date, Trade]]:
        return [
            (
                date(2026, 11, 1) + timedelta(days=index),
                _trade(0.5 if index % 2 == 0 else -0.5, fill=0.5),
            )
            for index in range(days)
        ]

    assert walk_forward_bankroll(rows_for(20), bankroll=100.0).sharpe is None
    summary = walk_forward_bankroll(rows_for(30), bankroll=100.0)

    assert summary.days == 30
    assert summary.sharpe == pytest.approx(0.0)


def test_walk_forward_keeps_max_fraction_when_absolute_dd_is_larger() -> None:
    rows = [
        (date(2026, 11, 10), _trade(-0.5, fill=0.5)),
        (date(2026, 11, 11), _trade(0.99, fill=0.01)),
        (date(2026, 11, 12), _trade(-0.5, fill=0.5)),
        (date(2026, 11, 12), _trade(0.005, fill=0.995)),
    ]

    summary = walk_forward_bankroll(rows, bankroll=100.0, daily_fraction=0.1)

    assert summary.max_drawdown > 10.0
    assert summary.max_drawdown_fraction == pytest.approx(0.1)


def test_walk_forward_skips_zero_cost_trades() -> None:
    rows = [
        (date(2026, 11, 10), _trade(1.0, fill=0.0)),
        (date(2026, 11, 10), _trade(0.5, fill=0.5)),
    ]

    summary = walk_forward_bankroll(rows, bankroll=100.0, daily_fraction=0.1)

    assert summary.skipped == 1
    assert summary.trades == 1
    assert summary.days == 1
    assert summary.final_bankroll == pytest.approx(110.0)


def test_walk_forward_halts_after_daily_loss_limit() -> None:
    day_one = date(2026, 11, 10)
    day_two = date(2026, 11, 11)
    rows = [
        (day_one, _trade(-0.5, fill=0.5)),
        (day_two, _trade(0.5, fill=0.5)),
    ]

    summary = walk_forward_bankroll(
        rows,
        bankroll=100.0,
        daily_fraction=0.1,
        max_daily_loss_fraction=0.1,
    )

    assert summary.halted is True
    assert summary.halt_reason == "daily_loss_limit"
    assert summary.days == 1
    assert summary.trades == 1
    assert summary.final_bankroll == pytest.approx(90.0)


def test_walk_forward_halts_after_drawdown_limit() -> None:
    day_one = date(2026, 11, 10)
    day_two = date(2026, 11, 11)
    rows = [
        (day_one, _trade(-0.5, fill=0.5)),
        (day_two, _trade(0.5, fill=0.5)),
    ]

    summary = walk_forward_bankroll(
        rows,
        bankroll=100.0,
        daily_fraction=0.1,
        max_drawdown_fraction=0.1,
    )

    assert summary.halted is True
    assert summary.halt_reason == "drawdown_limit"
    assert summary.days == 1
    assert summary.trades == 1


def test_invert_trade_flips_binary_payoff() -> None:
    winner = invert_trade(_trade(0.5, fill=0.5))
    loser = invert_trade(_trade(-0.5, fill=0.5))

    assert winner.won is False
    assert winner.pnl == pytest.approx(-0.5)
    assert loser.won is True
    assert loser.pnl == pytest.approx(0.5)


def test_stress_walk_forward_perturbs_selected_rows() -> None:
    day_one = date(2026, 11, 10)
    day_two = date(2026, 11, 11)
    day_three = date(2026, 11, 12)
    rows = [
        (day_one, _trade(0.75, fill=0.25)),
        (day_two, _trade(-0.5, fill=0.5)),
        (day_three, _trade(0.5, fill=0.5)),
    ]

    runs = stress_walk_forward(rows, bankroll=100.0, daily_fraction=0.1)
    by_name = {run.name: run for run in runs}

    assert list(by_name) == [
        "base",
        "drop_latest_date",
        "api_gap",
        "invert_outcomes",
        "fee_plus_50",
        "fill_minus_30",
        "halve_budget",
    ]
    assert by_name["base"].summary.days == 3
    assert by_name["base"].summary.final_bankroll == pytest.approx(128.7)
    assert by_name["drop_latest_date"].summary.days == 2
    assert by_name["drop_latest_date"].summary.final_bankroll == pytest.approx(117.0)
    assert by_name["api_gap"].summary.days == 2
    assert by_name["api_gap"].summary.final_bankroll == pytest.approx(143.0)
    assert by_name["invert_outcomes"].summary.final_bankroll == pytest.approx(89.1)
    assert by_name["fee_plus_50"].summary.final_bankroll == pytest.approx(128.7)
    assert by_name["fill_minus_30"].fill_fraction == pytest.approx(0.7)
    assert by_name["fill_minus_30"].summary.final_bankroll == pytest.approx(120.4071)
    assert by_name["halve_budget"].daily_fraction == pytest.approx(0.05)
    assert all(run.summary.halted is False for run in runs)


def test_stress_walk_forward_applies_fee_and_fill_shocks() -> None:
    target = date(2026, 11, 10)
    trade = Trade(
        bracket="a",
        model_probability=0.8,
        market_probability=0.7,
        fill=0.5,
        fee=0.05,
        pnl=0.45,
        won=True,
    )

    runs = stress_walk_forward(
        [(target, trade)],
        bankroll=100.0,
        daily_fraction=0.1,
    )
    by_name = {run.name: run for run in runs}

    assert by_name["base"].summary.final_bankroll == pytest.approx(108.181818)
    assert by_name["fee_plus_50"].summary.final_bankroll == pytest.approx(107.391304)
    assert by_name["fill_minus_30"].fill_fraction == pytest.approx(0.7)
    assert by_name["fill_minus_30"].summary.final_bankroll == pytest.approx(105.727273)


def test_walk_forward_validates_and_handles_empty_rows() -> None:
    summary = walk_forward_bankroll([], bankroll=100.0)
    assert summary.days == 0
    assert summary.final_bankroll == 100.0
    assert summary.sharpe is None
    with pytest.raises(ValueError):
        walk_forward_bankroll([], bankroll=0.0)
    with pytest.raises(ValueError):
        walk_forward_bankroll([], daily_fraction=0.0)
    with pytest.raises(ValueError):
        walk_forward_bankroll([], daily_fraction=1.1)
    with pytest.raises(ValueError):
        walk_forward_bankroll([], fill_fraction=0.0)
    with pytest.raises(ValueError):
        walk_forward_bankroll([], fill_fraction=1.1)
    with pytest.raises(ValueError):
        walk_forward_bankroll([], max_daily_loss_fraction=0.0)
    with pytest.raises(ValueError):
        walk_forward_bankroll([], max_drawdown_fraction=1.1)


def test_cluster_bootstrap_pnl_resamples_dates() -> None:
    rows = [
        (date(2026, 11, 10), _trade(1.0)),
        (date(2026, 11, 10), _trade(-2.0)),
        (date(2026, 11, 11), _trade(3.0)),
    ]
    low, high = cluster_bootstrap_pnl(rows, resamples=500, seed=7)

    assert low <= 2.0 <= high
    assert low < high
    assert cluster_bootstrap_pnl([], resamples=10) == (0.0, 0.0)
    with pytest.raises(ValueError):
        cluster_bootstrap_pnl(rows, resamples=0)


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
