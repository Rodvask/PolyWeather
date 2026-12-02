"""Integration tests for catalog retention (event/market snapshots).

The guards are the point of this file: a vintage is only deleted when nothing
reads it. Everything runs against ``TEST_DATABASE_URL`` and removes the rows it
created before it ends (retention commits, so a rollback is not enough).
"""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from polyweather.data.gamma import parse_gamma_event
from polyweather.domain.models import Bracket, BracketKind, SettlementStatistic, Unit
from polyweather.domain.predictions import BracketPrediction, PredictionRun
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore
from polyweather.storage.retention import get_spec, prune
from scripts import prune_catalog_snapshots

TEST_DSN = os.getenv("TEST_DATABASE_URL")


class _Cursor:
    def __init__(self, *, rowcount: int = 0, row: tuple[Any, ...] | None = None) -> None:
        self.rowcount = rowcount
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _Connection:
    """Records the order in which the CLI touches each table."""

    def __init__(self) -> None:
        self.deleted_from: list[str] = []

    def execute(self, sql: str, params: Any = None) -> _Cursor:
        del params
        if "pg_try_advisory_lock" in sql:
            return _Cursor(row=(True,))
        if "pg_advisory_unlock" in sql:
            return _Cursor(row=(True,))
        if sql.lstrip().startswith("WITH old"):
            match = re.search(r"SELECT ctid FROM (\w+)", sql)
            assert match is not None
            self.deleted_from.append(match.group(1))
            return _Cursor(rowcount=0)
        raise AssertionError(f"unexpected SQL: {sql}")

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None


class _Store:
    def __init__(self, conn: _Connection) -> None:
        self.conn = conn
        self.health: list[str] = []

    def __enter__(self) -> _Store:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def record_health(self, source: str, **_kwargs: object) -> None:
        self.health.append(source)

    def commit(self) -> None:
        return None


def test_catalog_cli_prunes_markets_before_events(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The event guard refuses a vintage that still has market rows."""
    conn = _Connection()
    store = _Store(conn)
    monkeypatch.setattr(
        "polyweather.storage.retention.PostgresStore",
        lambda dsn: store,
    )

    assert prune_catalog_snapshots.main(["--dsn", "postgresql://test", "--apply"]) == 0

    assert conn.deleted_from == ["market_snapshots", "event_snapshots"]
    assert store.health == ["prune_market_snapshots", "prune_event_snapshots"]
    assert "market_snapshots" in capsys.readouterr().out


def _event_payload(
    slug: str,
    market_ids: list[str],
    *,
    title: str | None = None,
    tick_size: float = 0.01,
) -> dict[str, object]:
    return {
        "id": f"event-{slug}",
        "slug": slug,
        "title": title or slug,
        "active": True,
        "closed": False,
        "negRisk": True,
        "markets": [
            {
                "id": market_id,
                "question": f"{market_id}?",
                "groupItemTitle": market_id,
                "slug": market_id,
                "conditionId": None,
                "clobTokenIds": f'["yes-{market_id}", "no-{market_id}"]',
                "outcomes": '["Yes", "No"]',
                "version": "v1",
                "orderMinSize": 5,
                "orderPriceMinTickSize": tick_size,
                "negRisk": True,
                "acceptingOrders": True,
                "closed": False,
            }
            for market_id in market_ids
        ],
    }


def _prediction(market_id: str, slug: str) -> BracketPrediction:
    return BracketPrediction(
        station_id="KLAX",
        statistic=SettlementStatistic.HIGHEST,
        event_id=f"event-{slug}",
        event_slug=slug,
        market_id=market_id,
        condition_id=None,
        yes_token=f"yes-{market_id}",
        bracket=Bracket(
            label="80°F",
            kind=BracketKind.CLOSED,
            low=Decimal("79.5"),
            high=Decimal("80.5"),
            unit=Unit.F,
            width=Decimal("1"),
        ),
        forecast_f=Decimal("80"),
        probability=0.5,
        probability_lcb=0.4,
        market_price=None,
        market_price_source=None,
        market_price_observed_at=None,
        edge=None,
        edge_lcb=None,
        features_hash=payload_hash({"market_id": market_id}),
    )


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_catalog_prune_keeps_referenced_newest_and_child_vintages() -> None:
    assert TEST_DSN is not None
    suffix = uuid4().hex[:8]
    referenced_slug = f"catalog-referenced-{suffix}"
    churn_slug = f"catalog-churn-{suffix}"
    empty_slug = f"catalog-empty-{suffix}"
    only_slug = f"catalog-only-{suffix}"
    recent_slug = f"catalog-recent-{suffix}"
    referenced_market = f"{referenced_slug}-market"
    churn_market = f"{churn_slug}-market"
    only_market = f"{only_slug}-market"
    recent_market = f"{recent_slug}-market"

    config = {"model": "test", "retention": suffix}
    now = datetime.now(UTC)
    run = PredictionRun(
        as_of=now - timedelta(days=90),
        data_cutoff=(now - timedelta(days=91)).date(),
        target_date=(now - timedelta(days=90)).date(),
        model="gfs_seamless",
        model_version=f"retention-test-{suffix}",
        lead_days=1,
        min_samples=60,
        confidence=0.95,
        config_hash=payload_hash(config),
        config=config,
    )
    slugs = (referenced_slug, churn_slug, empty_slug, only_slug, recent_slug)
    old = now - timedelta(days=120)
    slightly_newer = now - timedelta(days=119)

    with PostgresStore(TEST_DSN) as store:
        try:
            events: dict[str, int] = {}
            for slug, market_ids, observed_at in (
                (referenced_slug, [referenced_market], old),
                (churn_slug, [churn_market], old),
                (only_slug, [only_market], old),
            ):
                event = parse_gamma_event(_event_payload(slug, market_ids))
                events[slug] = store.record_event(event, observed_at)
                for market in event.markets:
                    store.record_market(events[slug], market)

            # An old event vintage with no markets and no reader: only the
            # newest vintage of an event is kept.
            empty_v1 = parse_gamma_event(_event_payload(empty_slug, []))
            events[empty_slug] = store.record_event(empty_v1, old)
            empty_v2 = parse_gamma_event(
                _event_payload(empty_slug, [], title=f"{empty_slug}-v2"),
            )
            store.record_event(empty_v2, slightly_newer)

            # A referenced market with two old vintages: both must survive.
            referenced_v2 = parse_gamma_event(
                _event_payload(
                    referenced_slug,
                    [referenced_market],
                    title=f"{referenced_slug}-v2",
                    tick_size=0.001,
                ),
            )
            referenced_v1_event = events[referenced_slug]
            events[referenced_slug] = store.record_event(referenced_v2, slightly_newer)
            store.record_market(events[referenced_slug], referenced_v2.markets[0])

            # A second old vintage of the same market with a changed stable
            # projection: the newest row must survive, the older one must not.
            churn_v2 = parse_gamma_event(
                _event_payload(
                    churn_slug,
                    [churn_market],
                    title=f"{churn_slug}-v2",
                    tick_size=0.001,
                ),
            )
            churn_v1_event = events[churn_slug]
            events[churn_slug] = store.record_event(churn_v2, slightly_newer)
            store.record_market(events[churn_slug], churn_v2.markets[0])

            # A recent vintage must survive the window untouched.
            recent_event = parse_gamma_event(_event_payload(recent_slug, [recent_market]))
            recent_event_id = store.record_event(recent_event, now - timedelta(days=1))
            store.record_market(recent_event_id, recent_event.markets[0])

            # A prediction row references one old market.
            store.record_prediction_run(run, [_prediction(referenced_market, referenced_slug)])

            # Age the catalog rows: retention measures reception age and the
            # writer always inserts with now(). Every synthetic market row here
            # is old, including the newest one of each market, so "kept" means
            # the guard kept it, not the window.
            store.conn.execute(
                """
                UPDATE market_snapshots
                SET created_at = %s
                WHERE market_id = ANY(%s)
                """,
                (
                    old,
                    [referenced_market, churn_market, only_market],
                ),
            )
            empty_v1_event = store.conn.execute(
                "SELECT min(snapshot_id) FROM event_snapshots WHERE event_id = %s",
                (f"event-{empty_slug}",),
            ).fetchone()[0]
            for event_id_value in (
                events[referenced_slug],
                referenced_v1_event,
                events[churn_slug],
                churn_v1_event,
                events[only_slug],
                empty_v1_event,
            ):
                store.conn.execute(
                    "UPDATE event_snapshots SET created_at = %s WHERE snapshot_id = %s",
                    (old, event_id_value),
                )

            market_result = prune(
                store,
                get_spec("market_snapshots"),
                keep=timedelta(days=30),
                batch_size=100,
                apply=True,
            )
            event_result = prune(
                store,
                get_spec("event_snapshots"),
                keep=timedelta(days=30),
                batch_size=100,
                apply=True,
            )
            assert market_result["deleted"] >= 1
            assert event_result["deleted"] >= 1

            remaining = dict(
                store.conn.execute(
                    """
                    SELECT market_id, count(*)
                    FROM market_snapshots
                    WHERE market_id = ANY(%s)
                    GROUP BY market_id
                    """,
                    (
                        [referenced_market, churn_market, only_market, recent_market],
                    ),
                ).fetchall(),
            )
            # A referenced market keeps every vintage, at any age.
            assert remaining[referenced_market] == 2
            # Churn keeps only the newest row of the market, in the newest vintage.
            assert remaining[churn_market] == 1
            assert store.conn.execute(
                "SELECT event_snapshot_id FROM market_snapshots WHERE market_id = %s",
                (churn_market,),
            ).fetchone() == (events[churn_slug],)
            # A market that changed once keeps its only (newest) row.
            assert remaining[only_market] == 1
            assert remaining[recent_market] == 1

            event_ids = dict(
                store.conn.execute(
                    """
                    SELECT event_id, count(*)
                    FROM event_snapshots
                    WHERE event_id = ANY(%s)
                    GROUP BY event_id
                    """,
                    ([f"event-{slug}" for slug in slugs],),
                ).fetchall(),
            )
            # A referenced market keeps both of its event vintages alive.
            assert event_ids[f"event-{referenced_slug}"] == 2
            # Churn keeps the vintage that owns the newest market row.
            assert event_ids[f"event-{churn_slug}"] == 1
            # An old superseded vintage with no reader and no child rows is
            # pruned; the newest vintage of the event stays.
            assert event_ids[f"event-{empty_slug}"] == 1
            assert store.conn.execute(
                "SELECT snapshot_id, title FROM event_snapshots WHERE event_id = %s",
                (f"event-{empty_slug}",),
            ).fetchone() == (store.conn.execute(
                "SELECT max(snapshot_id) FROM event_snapshots WHERE event_id = %s",
                (f"event-{empty_slug}",),
            ).fetchone()[0], f"{empty_slug}-v2")
            # A vintage that still owns the newest market row survives.
            assert event_ids[f"event-{only_slug}"] == 1
            assert event_ids[f"event-{recent_slug}"] == 1
        finally:
            store.conn.execute(
                "DELETE FROM prediction_runs WHERE model_version = %s",
                (run.model_version,),
            )
            store.conn.execute(
                "DELETE FROM event_snapshots WHERE event_id = ANY(%s)",
                ([f"event-{slug}" for slug in slugs],),
            )
            store.conn.commit()
