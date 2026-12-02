"""Tick tables dedupe rows that contain NULL columns.

Postgres treats NULLs as distinct in a plain UNIQUE constraint, so an
``ON CONFLICT DO NOTHING`` insert let a partial top-of-book quote (missing bid
or ask) or a trade without an aggressor side land twice. The unique constraints
must be ``NULLS NOT DISTINCT`` so a replay of the same WSS event stays one row.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from polyweather.domain.models import QuoteTickRecord, TradeTickRecord
from polyweather.storage.postgres import PostgresStore

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def quote_tick(
    token_id: str,
    instrument_id: str,
    observed_at: datetime,
    *,
    bid_price: Decimal | None,
    ask_price: Decimal | None,
) -> QuoteTickRecord:
    return QuoteTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id="market-1",
        bid_price=bid_price,
        ask_price=ask_price,
        bid_size=Decimal("10"),
        ask_size=Decimal("12"),
        observed_at=observed_at,
        received_at=observed_at + timedelta(milliseconds=250),
    )


def trade_tick(
    token_id: str,
    instrument_id: str,
    observed_at: datetime,
    *,
    aggressor_side: str | None,
) -> TradeTickRecord:
    return TradeTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id="market-1",
        price=Decimal("0.5"),
        size=Decimal("5"),
        aggressor_side=aggressor_side,
        exchange_trade_id="trade-1",
        observed_at=observed_at,
        received_at=observed_at + timedelta(milliseconds=250),
    )


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
@pytest.mark.parametrize(
    ("bid_price", "ask_price"),
    [
        pytest.param(None, Decimal("0.52"), id="null-bid"),
        pytest.param(Decimal("0.48"), None, id="null-ask"),
        pytest.param(None, None, id="null-both"),
    ],
)
def test_quote_ticks_dedupe_rows_with_null_prices(
    bid_price: Decimal | None,
    ask_price: Decimal | None,
) -> None:
    assert TEST_DSN is not None
    token_id = f"test-token-{uuid4()}"
    instrument_id = f"0xtest-{token_id}.POLYMARKET"
    observed_at = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    tick = quote_tick(
        token_id,
        instrument_id,
        observed_at,
        bid_price=bid_price,
        ask_price=ask_price,
    )
    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_quote_ticks([tick]) == 1
            assert store.record_quote_ticks([tick]) == 0
            rows = store.conn.execute(
                """
                SELECT bid_price, ask_price, received_at
                FROM quote_ticks
                WHERE token_id = %s
                """,
                (token_id,),
            ).fetchall()
            assert rows == [(bid_price, ask_price, tick.received_at)]
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_trade_ticks_dedupe_rows_with_null_aggressor_side() -> None:
    assert TEST_DSN is not None
    token_id = f"test-token-{uuid4()}"
    instrument_id = f"0xtest-{token_id}.POLYMARKET"
    observed_at = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    tick = trade_tick(token_id, instrument_id, observed_at, aggressor_side=None)
    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_trade_ticks([tick]) == 1
            assert store.record_trade_ticks([tick]) == 0
            rows = store.conn.execute(
                """
                SELECT price, size, aggressor_side, received_at
                FROM trade_ticks
                WHERE token_id = %s
                """,
                (token_id,),
            ).fetchall()
            assert rows == [
                (tick.price, tick.size, None, tick.received_at),
            ]
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_ticks_that_differ_in_a_key_column_are_kept() -> None:
    """Dedupe must not collapse distinct quotes or trades sharing a timestamp."""
    assert TEST_DSN is not None
    token_id = f"test-token-{uuid4()}"
    instrument_id = f"0xtest-{token_id}.POLYMARKET"
    observed_at = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    with PostgresStore(TEST_DSN) as store:
        try:
            assert (
                store.record_quote_ticks(
                    [
                        quote_tick(
                            token_id,
                            instrument_id,
                            observed_at,
                            bid_price=None,
                            ask_price=Decimal("0.52"),
                        ),
                        quote_tick(
                            token_id,
                            instrument_id,
                            observed_at,
                            bid_price=None,
                            ask_price=Decimal("0.53"),
                        ),
                        quote_tick(
                            token_id,
                            instrument_id,
                            observed_at,
                            bid_price=Decimal("0.48"),
                            ask_price=Decimal("0.52"),
                        ),
                    ],
                )
                == 3
            )
            assert (
                store.record_trade_ticks(
                    [
                        trade_tick(token_id, instrument_id, observed_at, aggressor_side=None),
                        trade_tick(token_id, instrument_id, observed_at, aggressor_side="BUY"),
                    ],
                )
                == 2
            )
            assert (
                store.conn.execute(
                    "SELECT count(*) FROM quote_ticks WHERE token_id = %s",
                    (token_id,),
                ).fetchone()[0]
                == 3
            )
            assert (
                store.conn.execute(
                    "SELECT count(*) FROM trade_ticks WHERE token_id = %s",
                    (token_id,),
                ).fetchone()[0]
                == 2
            )
        finally:
            store.conn.rollback()
