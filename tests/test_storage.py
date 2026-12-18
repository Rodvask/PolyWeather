from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from polyweather.data.metar import MetarReport
from polyweather.domain.models import QuoteTickRecord, TradeTickRecord
from polyweather.storage import payload_hash
from polyweather.storage import postgres as postgres_module
from polyweather.storage.postgres import (
    MIGRATION_LOCK_KEY,
    PostgresStore,
    apply_migrations,
    table_row_counts,
)

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def test_payload_hash_is_canonical() -> None:
    assert payload_hash({"b": 2, "a": 1}) == payload_hash({"a": 1, "b": 2})
    assert payload_hash({"a": Decimal("1.5")}) == payload_hash({"a": "1.5"})


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_quote_and_trade_ticks_are_append_only() -> None:
    assert TEST_DSN is not None
    token_id = f"test-token-{uuid4()}"
    instrument_id = f"0xtest-{token_id}.POLYMARKET"
    observed_at = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    quote = QuoteTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id="market-1",
        bid_price=Decimal("0.48"),
        ask_price=Decimal("0.52"),
        bid_size=Decimal("10"),
        ask_size=Decimal("12"),
        observed_at=observed_at,
        received_at=observed_at + timedelta(milliseconds=250),
    )
    trade = TradeTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id="market-1",
        price=Decimal("0.50"),
        size=Decimal("5"),
        aggressor_side="BUY",
        exchange_trade_id="trade-1",
        observed_at=observed_at,
        received_at=observed_at + timedelta(milliseconds=250),
    )
    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_quote_ticks([quote]) == 1
            assert store.record_quote_ticks([quote]) == 0
            assert store.record_trade_ticks([trade]) == 1
            assert store.record_trade_ticks([trade]) == 0
            quote_row = store.conn.execute(
                """
                SELECT token_id, observed_at, bid_price, ask_price, bid_size, ask_size
                FROM quote_ticks WHERE token_id = %s
                """,
                (token_id,),
            ).fetchone()
            assert quote_row == (
                token_id,
                observed_at,
                Decimal("0.480000"),
                Decimal("0.520000"),
                Decimal("10.000000"),
                Decimal("12.000000"),
            )
            trade_row = store.conn.execute(
                """
                SELECT token_id, observed_at, price, size, aggressor_side
                FROM trade_ticks WHERE token_id = %s
                """,
                (token_id,),
            ).fetchone()
            assert trade_row == (
                token_id,
                observed_at,
                Decimal("0.500000"),
                Decimal("5.000000"),
                "BUY",
            )
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_metar_revision_is_append_only() -> None:
    assert TEST_DSN is not None
    observed_at = datetime(2026, 11, 10, 1, 53, tzinfo=UTC)
    report = MetarReport(
        station_icao="KZZZ",
        observed_at_utc=observed_at,
        report_type="METAR",
        raw="METAR KZZZ 100153Z 27008KT 10SM CLR 23/17 A3000 RMK AO2 T02280172",
        temp_c=Decimal("22.8"),
        dewpoint_c=Decimal("17.2"),
        is_correction=False,
    )
    correction = MetarReport(
        station_icao="KZZZ",
        observed_at_utc=observed_at,
        report_type="METAR",
        raw="METAR COR KZZZ 100153Z 27008KT 10SM CLR 22/17 A3000 RMK AO2 T02220172",
        temp_c=Decimal("22.2"),
        dewpoint_c=Decimal("17.2"),
        is_correction=True,
    )

    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_metar(report) is True
            assert store.record_metar(report) is False
            assert store.record_metar(correction) is True
            rows = store.conn.execute(
                """
                SELECT report_type, is_correction, temp_c
                FROM metar_reports
                WHERE station_icao = 'KZZZ' AND observed_at_utc = %s
                ORDER BY is_correction
                """,
                (observed_at,),
            ).fetchall()
            assert rows == [("METAR", False, Decimal("22.8")), ("METAR", True, Decimal("22.2"))]
            store.record_health("metar-integration-test", last_ts=observed_at, status="ok", lag_s=0)
            assert store.conn.execute(
                "SELECT status FROM data_health WHERE source = 'metar-integration-test'"
            ).fetchone() == ("ok",)
        finally:
            store.conn.rollback()


class _MigrationCursor:
    def __init__(self, row: tuple[object, ...] | None = None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _MigrationTransaction:
    def __enter__(self) -> _MigrationTransaction:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class _MigrationConnection:
    def __init__(self, *, fail_sql: str | None = None) -> None:
        self.fail_sql = fail_sql
        self.applied: set[object] = set()
        self.statements: list[tuple[str, object]] = []
        self.rollbacks = 0
        self.unlocks = 0

    def execute(self, query: str, params: object = None) -> _MigrationCursor:
        text = " ".join(query.split())
        self.statements.append((text, params))
        if "pg_advisory_lock" in text:
            return _MigrationCursor()
        if "pg_advisory_unlock" in text:
            self.unlocks += 1
            return _MigrationCursor((True,))
        if "SELECT 1 FROM schema_migrations" in text:
            return _MigrationCursor((1,) if params[0] in self.applied else None)
        if "INSERT INTO schema_migrations" in text:
            self.applied.add(params[0])
            return _MigrationCursor()
        if self.fail_sql is not None and text == self.fail_sql:
            raise RuntimeError("migration failed")
        return _MigrationCursor()

    def transaction(self) -> _MigrationTransaction:
        return _MigrationTransaction()

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        self.rollbacks += 1


def test_apply_migrations_serialises_with_advisory_lock(tmp_path, monkeypatch) -> None:
    (tmp_path / "0001_probe.sql").write_text(
        "CREATE TABLE migration_probe (id INTEGER);",
        encoding="utf-8",
    )
    monkeypatch.setattr("polyweather.storage.postgres.MIGRATIONS_DIR", tmp_path)
    conn = _MigrationConnection()

    apply_migrations(conn)

    assert conn.applied == {"0001_probe.sql"}
    assert conn.unlocks == 1
    statements = [statement for statement, _ in conn.statements]
    lock_at = statements.index("SELECT pg_advisory_lock(%s)")
    check_at = next(
        index for index, statement in enumerate(statements)
        if statement == "SELECT 1 FROM schema_migrations WHERE version = %s"
    )
    unlock_at = statements.index("SELECT pg_advisory_unlock(%s)")
    assert lock_at < check_at < unlock_at
    assert conn.statements[lock_at][1] == (MIGRATION_LOCK_KEY,)


def test_apply_migrations_releases_lock_after_failure(tmp_path, monkeypatch) -> None:
    (tmp_path / "0001_broken.sql").write_text(
        "ALTER TABLE missing_table ADD COLUMN x INTEGER;",
        encoding="utf-8",
    )
    monkeypatch.setattr("polyweather.storage.postgres.MIGRATIONS_DIR", tmp_path)
    conn = _MigrationConnection(fail_sql="ALTER TABLE missing_table ADD COLUMN x INTEGER;")

    with pytest.raises(RuntimeError, match="migration failed"):
        apply_migrations(conn)

    assert conn.unlocks == 1
    assert conn.rollbacks >= 1
    assert conn.applied == set()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_apply_migrations_commits_before_connection_close(tmp_path, monkeypatch) -> None:
    (tmp_path / "0001_probe.sql").write_text(
        "CREATE TABLE migration_probe (id INTEGER);",
        encoding="utf-8",
    )
    monkeypatch.setattr("polyweather.storage.postgres.MIGRATIONS_DIR", tmp_path)
    schema = f"migration_test_{uuid4().hex[:12]}"

    conn = psycopg.connect(TEST_DSN, autocommit=False)
    try:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        conn.commit()
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        conn.commit()
        apply_migrations(conn)
        # The caller closes without an explicit commit; apply_migrations must
        # have persisted both the DDL and its schema_migrations row.
    finally:
        conn.close()

    check = psycopg.connect(TEST_DSN, autocommit=False)
    try:
        check.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        check.commit()
        versions = check.execute("SELECT version FROM schema_migrations").fetchall()
        assert versions == [("0001_probe.sql",)]
        assert check.execute("SELECT to_regclass('migration_probe')").fetchone() == (
            "migration_probe",
        )
    finally:
        check.rollback()
        check.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        check.commit()
        check.close()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_table_row_counts_uses_estimates_only_for_large_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert TEST_DSN is not None
    big = f"rowcount_big_{uuid4().hex[:8]}"
    small = f"rowcount_small_{uuid4().hex[:8]}"
    with psycopg.connect(TEST_DSN) as conn:
        try:
            for name, rows in ((big, 50), (small, 3)):
                conn.execute(sql.SQL("CREATE TABLE {} (n int)").format(sql.Identifier(name)))
                conn.execute(
                    sql.SQL("INSERT INTO {} SELECT generate_series(1, %s)").format(
                        sql.Identifier(name),
                    ),
                    (rows,),
                )
            conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(big)))
            # Rows added after ANALYZE are invisible to the estimate.
            conn.execute(sql.SQL("INSERT INTO {} VALUES (0)").format(sql.Identifier(big)))
            monkeypatch.setattr(postgres_module, "EXACT_COUNT_BELOW", 10)
            counts = table_row_counts(conn, [big, small])
            # The analyzed table reports its estimate; the never-analyzed one is exact.
            assert counts == {big: 50, small: 3}
        finally:
            conn.rollback()
