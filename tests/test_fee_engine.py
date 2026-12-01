"""Validate the in-repo taker fee against the documented Polymarket schedule.

Ported from ``tests/test_nautilus_fee.py``: the fee schedule mirrors the
weather-market Gamma metadata (rate 0.05, exponent 1, taker-only), and the
engine charges ``fee = rate * shares * price * (1 - price)`` per fill. The
shared ``paper_fill_asks`` helper owns that formula, so the engine and the
paper path must agree.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from polyweather.execution.fill_engine import (
    BookSnapshot,
    Level,
    Quote,
    run_entry_backtest,
    run_l2_entry_backtest,
)
from polyweather.models.economics import paper_fill_asks

TS = 1_700_000_000_000_000_000
FEE_RATE = 0.05


def _quote(price: str) -> Quote:
    ask = Decimal(price)
    return Quote(
        ts_ns=TS,
        bid=max(Decimal("0.001"), ask - Decimal("0.01")),
        ask=ask,
        bid_size=Decimal("100"),
        ask_size=Decimal("100"),
    )


@pytest.mark.parametrize(
    ("price", "expected_fee"),
    [("0.5", 1.25), ("0.1", 0.45), ("0.71", 1.0295)],
)
def test_engine_fee_matches_documented_formula(price: str, expected_fee: float) -> None:
    result = run_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        quotes=[_quote(price)],
        quantity=Decimal("100"),
        limit_price=Decimal(price),
    )

    assert len(result.fills) == 1
    assert float(result.commission) == pytest.approx(expected_fee)


def test_engine_fee_matches_paper_fill_for_multiple_levels() -> None:
    book = BookSnapshot(
        ts_ns=TS,
        bids=(Level(Decimal("0.490"), Decimal("100")),),
        asks=(Level(Decimal("0.500"), Decimal("5")), Level(Decimal("0.520"), Decimal("6"))),
    )
    result = run_l2_entry_backtest(
        token_id="TEST",
        market_id="market-1",
        books=[book],
        quantity=Decimal("10"),
        limit_price=Decimal("0.550"),
    )
    paper = paper_fill_asks(
        [(0.5, 5.0), (0.52, 6.0)],
        max_shares=10,
        max_price=0.55,
        min_order_size=1,
        fee_rate=FEE_RATE,
    )

    assert paper is not None
    assert float(result.commission) == pytest.approx(paper.fee)
