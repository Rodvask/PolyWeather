"""Integration tests for Data API trade/activity retention."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from polyweather.data.data_api import DataApiActivity, DataApiTrade
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore
from polyweather.storage.retention import get_spec, prune

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def _trade(condition_id: str, token_id: str, observed_at: datetime) -> DataApiTrade:
    raw = {"condition_id": condition_id, "observed_at": observed_at.isoformat()}
    return DataApiTrade(
        condition_id=condition_id,
        token_id=token_id,
        proxy_wallet=None,
        side="BUY",
        price=Decimal("0.5"),
        size=Decimal("5"),
        observed_at=observed_at,
        transaction_hash=None,
        outcome_index=0,
        raw=raw,
        row_hash=payload_hash(raw),
    )


def _activity(wallet: str, observed_at: datetime) -> DataApiActivity:
    raw = {"proxy_wallet": wallet, "observed_at": observed_at.isoformat()}
    return DataApiActivity(
        proxy_wallet=wallet,
        condition_id=None,
        token_id=None,
        activity_type="TRADE",
        side="BUY",
        price=Decimal("0.5"),
        size=Decimal("5"),
        usdc_size=Decimal("2.5"),
        observed_at=observed_at,
        transaction_hash=None,
        outcome_index=None,
        raw=raw,
        row_hash=payload_hash(raw),
    )


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_data_api_prune_is_bounded_by_the_documented_corpus() -> None:
    assert TEST_DSN is not None
    suffix = uuid4().hex[:8]
    condition_id = f"0xretention{suffix}"
    token_id = f"data-api-token-{suffix}"
    wallet = f"data-api-wallet-{suffix}"
    now = datetime.now(UTC)
    old_at = now - timedelta(days=800)
    recent_at = now - timedelta(days=1)

    trades = [
        _trade(condition_id, token_id, old_at),
        _trade(condition_id, token_id, recent_at),
    ]
    activity = [
        _activity(wallet, old_at),
        _activity(wallet, recent_at),
    ]

    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_data_api_trades(trades) == 2
            assert store.record_data_api_activity(activity) == 2

            trade_result = prune(
                store,
                get_spec("data_api_trades"),
                keep=timedelta(days=730),
                batch_size=100,
                apply=True,
            )
            activity_result = prune(
                store,
                get_spec("data_api_activity"),
                keep=timedelta(days=730),
                batch_size=100,
                apply=True,
            )
            assert trade_result["deleted"] >= 1
            assert activity_result["deleted"] >= 1

            assert store.conn.execute(
                "SELECT observed_at FROM data_api_trades WHERE token_id = %s",
                (token_id,),
            ).fetchall() == [(recent_at,)]
            assert store.conn.execute(
                "SELECT observed_at FROM data_api_activity WHERE proxy_wallet = %s",
                (wallet,),
            ).fetchall() == [(recent_at,)]
        finally:
            store.conn.execute(
                "DELETE FROM data_api_trades WHERE token_id = %s",
                (token_id,),
            )
            store.conn.execute(
                "DELETE FROM data_api_activity WHERE proxy_wallet = %s",
                (wallet,),
            )
            store.conn.commit()
