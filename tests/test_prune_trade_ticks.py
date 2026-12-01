"""Integration tests for forward trade-tick retention."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from polyweather.domain.models import TradeTickRecord
from polyweather.storage.postgres import PostgresStore
from polyweather.storage.retention import get_spec, prune

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def test_trade_ticks_keep_matches_the_quote_window() -> None:
    # The execution-style report reads trades and quotes in the same window.
    spec = get_spec("trade_ticks")
    assert spec.keep == timedelta(days=8)
    assert spec.min_keep == timedelta(days=8)


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_trade_prune_deletes_only_rows_outside_the_window() -> None:
    assert TEST_DSN is not None
    token_id = f"trade-prune-{uuid4()}"
    instrument_id = f"{token_id}.POLYMARKET"
    now = datetime.now(UTC)
    old_at = now - timedelta(days=20)
    older_at = now - timedelta(days=25)
    recent_at = now - timedelta(days=1)

    def trade(observed_at: datetime) -> TradeTickRecord:
        return TradeTickRecord(
            token_id=token_id,
            instrument_id=instrument_id,
            market_id="trade-prune-market",
            price=Decimal("0.50"),
            size=Decimal("5"),
            aggressor_side="BUY",
            exchange_trade_id=None,
            observed_at=observed_at,
            received_at=observed_at,
        )

    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_trade_ticks([trade(old_at), trade(older_at), trade(recent_at)]) == 3

            result = prune(
                store,
                get_spec("trade_ticks"),
                keep=timedelta(days=8),
                batch_size=100,
                apply=True,
            )
            assert result["deleted"] >= 2
            assert result["applied"] is True

            remaining = store.conn.execute(
                "SELECT received_at FROM trade_ticks WHERE token_id = %s",
                (token_id,),
            ).fetchall()
            assert remaining == [(recent_at,)]
        finally:
            store.conn.execute("DELETE FROM trade_ticks WHERE token_id = %s", (token_id,))
            store.conn.commit()
