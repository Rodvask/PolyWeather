"""Contract tests for the in-repo Polymarket fill/settlement engine.

Ported from ``tests/test_nautilus_backtest.py`` when the NautilusTrader backtest
harness was replaced by ``polyweather.execution.fill_engine``. The numeric
expectations are unchanged because the fee, fill, and settlement contract is
unchanged.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from polyweather.execution import OrderPolicy, plan_buy_order
from polyweather.execution.fill_engine import (
    BookSnapshot,
    Level,
    Quote,
    run_entry_backtest,
    run_l2_entry_backtest,
    run_plan_backtest,
)

TS = 1_700_000_000_000_000_000
SECOND = 1_000_000_000


def _quote(ts_ns: int, bid: str, ask: str) -> Quote:
    return Quote(
        ts_ns=ts_ns,
        bid=Decimal(bid),
        ask=Decimal(ask),
        bid_size=Decimal("100"),
        ask_size=Decimal("100"),
    )


def test_entry_fill_uses_polymarket_fee_and_settles_at_redemption() -> None:
    result = run_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        quotes=[_quote(TS, "0.490", "0.500")],
        quantity=Decimal("10"),
        limit_price=Decimal("0.500"),
        settlement_price=Decimal("1.000"),
    )

    assert len(result.fills) == 1
    assert result.fills[0].price == Decimal("0.500")
    assert result.fills[0].quantity == Decimal("10")
    assert result.fills[0].commission == Decimal("0.125")
    assert result.average_price == Decimal("0.500")
    assert result.cost == Decimal("5.125")
    assert result.account_pnl == Decimal("4.875")
    assert result.redemption_pnl(won=True) == Decimal("4.875")
    assert result.redemption_pnl(won=False) == Decimal("-5.125")


def test_entry_does_not_fill_when_ask_is_above_limit() -> None:
    result = run_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        quotes=[_quote(TS, "0.480", "0.500")],
        quantity=Decimal("10"),
        limit_price=Decimal("0.490"),
    )

    assert result.fills == ()
    assert result.filled_quantity == 0
    assert result.account_pnl is None
    assert result.redemption_pnl(won=True) == 0


def test_entry_waits_for_the_configured_quote_timestamp() -> None:
    result = run_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        quotes=[
            _quote(TS, "0.390", "0.400"),
            _quote(TS + SECOND, "0.490", "0.500"),
        ],
        quantity=Decimal("10"),
        limit_price=Decimal("0.500"),
        entry_ts_ns=TS + SECOND,
    )

    assert len(result.fills) == 1
    assert result.fills[0].ts_ns == TS + SECOND
    assert result.fills[0].price == Decimal("0.500")


def test_entry_rejects_crossed_or_empty_inputs() -> None:
    with pytest.raises(ValueError, match="bid must not exceed ask"):
        _quote(TS, "0.510", "0.500")
    with pytest.raises(ValueError, match="at least one quote"):
        run_entry_backtest(
            token_id="TEST",
            market_id="market-1",
            quotes=[],
            quantity=Decimal("10"),
            limit_price=Decimal("0.500"),
        )
    with pytest.raises(ValueError, match="entry_ts_ns is after"):
        run_entry_backtest(
            token_id="TEST",
            market_id="market-1",
            quotes=[_quote(TS, "0.490", "0.500")],
            quantity=Decimal("10"),
            limit_price=Decimal("0.500"),
            entry_ts_ns=TS + SECOND,
        )


def test_settlement_zero_returns_the_entry_cost_only() -> None:
    result = run_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        quotes=[_quote(TS, "0.490", "0.500")],
        quantity=Decimal("10"),
        limit_price=Decimal("0.500"),
        settlement_price=Decimal("0.000"),
    )

    assert len(result.fills) == 1
    assert result.account_pnl == Decimal("-5.125")


def test_run_plan_backtest_uses_the_shared_intent_unchanged() -> None:
    plan = plan_buy_order(
        prediction_id=7,
        event_id="event-1",
        target_date=date(2026, 11, 11),
        station_id="NYC",
        statistic="highest",
        market_id="market-1",
        token_id="123456",
        bracket_label="70-71",
        probability_lcb=0.597,
        venue_min_order_size=5.0,
        asks=[(0.52, 20.0)],
        policy=OrderPolicy(
            max_shares=20.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
            max_depth_fraction=1.0,
        ),
        tick_size=0.01,
        config_hash="config-a",
        created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
    )
    assert plan is not None

    result = run_plan_backtest(
        plan=plan,
        quotes=[_quote(TS, "0.510", "0.520")],
        settlement_price=Decimal("1.000"),
    )

    assert plan.intent.limit_price == 0.59
    assert result.fills[0].quantity == Decimal("20")
    assert result.fills[0].price == Decimal("0.520")
    assert result.account_pnl == Decimal("9.3504")


def _book(asks: list[tuple[str, str]], bids: list[tuple[str, str]] | None = None) -> BookSnapshot:
    return BookSnapshot(
        ts_ns=TS,
        bids=tuple(Level(Decimal(price), Decimal(size)) for price, size in bids or []),
        asks=tuple(Level(Decimal(price), Decimal(size)) for price, size in asks),
    )


def test_l2_entry_walks_ask_depth_and_charges_each_fill() -> None:
    result = run_l2_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        books=[
            _book(
                bids=[("0.490", "100")],
                asks=[("0.500", "5"), ("0.520", "6"), ("0.600", "100")],
            ),
        ],
        quantity=Decimal("10"),
        limit_price=Decimal("0.550"),
        settlement_price=Decimal("1.000"),
    )

    assert [(fill.price, fill.quantity) for fill in result.fills] == [
        (Decimal("0.500"), Decimal("5")),
        (Decimal("0.520"), Decimal("5")),
    ]
    assert result.filled_quantity == Decimal("10")
    assert result.commission == Decimal("0.1249")
    assert result.cost == Decimal("5.2249")
    assert result.account_pnl == Decimal("4.7751")


def test_l2_limit_caps_the_walk_at_the_last_affordable_level() -> None:
    result = run_l2_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        books=[
            _book(
                bids=[("0.490", "100")],
                asks=[("0.500", "5"), ("0.520", "6")],
            ),
        ],
        quantity=Decimal("10"),
        limit_price=Decimal("0.510"),
        settlement_price=Decimal("1.000"),
    )

    assert [(fill.price, fill.quantity) for fill in result.fills] == [
        (Decimal("0.500"), Decimal("5")),
    ]
    assert result.account_pnl == Decimal("2.4375")


def test_l2_entry_waits_for_the_configured_snapshot() -> None:
    late = BookSnapshot(
        ts_ns=TS + SECOND,
        bids=(Level(Decimal("0.490"), Decimal("100")),),
        asks=(Level(Decimal("0.500"), Decimal("10")),),
    )
    result = run_l2_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        books=[_book(bids=[("0.490", "100")], asks=[("0.600", "10")]), late],
        quantity=Decimal("10"),
        limit_price=Decimal("0.500"),
        entry_ts_ns=TS + SECOND,
        settlement_price=Decimal("1.000"),
    )

    assert len(result.fills) == 1
    assert result.fills[0].ts_ns == TS + SECOND
    assert result.fills[0].price == Decimal("0.500")


def test_l2_snapshot_reset_discards_previous_asks() -> None:
    early = BookSnapshot(
        ts_ns=TS,
        bids=(Level(Decimal("0.390"), Decimal("100")),),
        asks=(Level(Decimal("0.400"), Decimal("100")),),
    )
    late = BookSnapshot(
        ts_ns=TS + SECOND,
        bids=(Level(Decimal("0.490"), Decimal("100")),),
        asks=(Level(Decimal("0.500"), Decimal("100")),),
    )
    result = run_l2_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        books=[early, late],
        quantity=Decimal("10"),
        limit_price=Decimal("0.500"),
        entry_ts_ns=TS + SECOND,
    )

    assert [(fill.price, fill.quantity) for fill in result.fills] == [
        (Decimal("0.500"), Decimal("10")),
    ]


def test_l2_rejects_crossed_or_empty_books() -> None:
    with pytest.raises(ValueError, match="crossed"):
        BookSnapshot(
            ts_ns=TS,
            bids=(Level(Decimal("0.510"), Decimal("1")),),
            asks=(Level(Decimal("0.500"), Decimal("1")),),
        )
    with pytest.raises(ValueError, match="at least one book"):
        run_l2_entry_backtest(
            token_id="TEST",
            market_id="market-1",
            books=[],
            quantity=Decimal("10"),
            limit_price=Decimal("0.500"),
        )
