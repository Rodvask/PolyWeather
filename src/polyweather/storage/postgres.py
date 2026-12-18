"""Postgres store for METAR reports, WSS ticks/book updates and data health.

Engine tables (``engine_*``) are handled by :mod:`polyweather.engine.store`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from polyweather.data.metar import MetarReport
from polyweather.domain.models import (
    MetarObservation,
    QuoteTickRecord,
    ReportType,
    TradeTickRecord,
    WssBookUpdateRecord,
)
from polyweather.storage import payload_hash

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
MIGRATION_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"polyweather.migrations").digest()[:8], "big", signed=True
)


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, autocommit=False)


# Above this planner estimate an exact count(*) is a full scan of a large
# append-only table; the display counts use the estimate instead.
EXACT_COUNT_BELOW = 100_000


def table_row_counts(conn: psycopg.Connection[Any], tables: Iterable[str]) -> dict[str, int]:
    """Return display row counts: exact for small tables, planner estimate for large.

    ``pg_class.reltuples`` is refreshed by autovacuum/ANALYZE and is -1 for a
    table never analyzed, which falls back to an exact count.
    """
    names = list(tables)
    with conn.cursor(row_factory=tuple_row) as cursor:
        estimates = {
            str(name): float(reltuples)
            for name, reltuples in cursor.execute(
                """
                SELECT c.relname, c.reltuples
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = current_schema() AND c.relname = ANY(%s)
                """,
                (names,),
            ).fetchall()
        }
        counts: dict[str, int] = {}
        for table in names:
            estimate = estimates.get(table, -1.0)
            if estimate >= EXACT_COUNT_BELOW:
                counts[table] = int(estimate)
            else:
                row = cursor.execute(f"SELECT count(*) FROM {table}").fetchone()
                counts[table] = int(row[0]) if row else 0
    return counts


def _release_migration_lock(conn: psycopg.Connection) -> None:
    """Release the migration lock without masking a migration failure."""
    try:
        conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_KEY,))
        conn.commit()
    except psycopg.Error:
        # A broken connection releases its session-level lock when it closes.
        conn.rollback()


def apply_migrations(conn: psycopg.Connection) -> None:
    """Apply unapplied SQL files in lexical order.

    A session-level advisory lock serialises concurrent starts, so two app or
    migration processes cannot both apply the same file.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    conn.commit()
    conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_KEY,))
    conn.commit()
    try:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            applied = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = %s",
                (path.name,),
            ).fetchone()
            if applied:
                continue
            # A preceding SELECT leaves an implicit transaction open. Close it so
            # the migration context is top-level and commits at exit.
            conn.commit()
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)",
                    (path.name,),
                )
        conn.commit()
    finally:
        _release_migration_lock(conn)


class PostgresStore:
    def __init__(self, dsn: str) -> None:
        self.conn = connect(dsn)
        apply_migrations(self.conn)

    def commit(self) -> None:
        self.conn.commit()

    def __enter__(self) -> PostgresStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.conn.close()

    def record_quote_ticks(self, records: Iterable[QuoteTickRecord]) -> int:
        rows = [
            (
                record.token_id,
                record.instrument_id,
                record.market_id,
                record.bid_price,
                record.ask_price,
                record.bid_size,
                record.ask_size,
                record.observed_at,
                record.received_at,
                record.source,
            )
            for record in records
        ]
        if not rows:
            return 0
        with self.conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO quote_ticks (
                    token_id, instrument_id, market_id, bid_price, ask_price,
                    bid_size, ask_size, observed_at, received_at, source
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                rows,
            )
            return cursor.rowcount

    def record_trade_ticks(self, records: Iterable[TradeTickRecord]) -> int:
        rows = [
            (
                record.token_id,
                record.instrument_id,
                record.market_id,
                record.price,
                record.size,
                record.aggressor_side,
                record.exchange_trade_id,
                record.observed_at,
                record.received_at,
                record.source,
            )
            for record in records
        ]
        if not rows:
            return 0
        with self.conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO trade_ticks (
                    token_id, instrument_id, market_id, price, size,
                    aggressor_side, exchange_trade_id, observed_at, received_at, source
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                rows,
            )
            return cursor.rowcount

    def record_wss_book_updates(self, records: Iterable[WssBookUpdateRecord]) -> int:
        rows = [
            (
                record.token_id,
                record.instrument_id,
                record.market_id,
                record.sequence,
                record.observed_at,
                record.received_at,
                record.source,
                record.is_snapshot,
                Jsonb(
                    [
                        {
                            "action": level.action,
                            "side": level.side,
                            "price": level.price,
                            "size": level.size,
                            "order_id": level.order_id,
                        }
                        for level in record.levels
                    ]
                ),
            )
            for record in records
        ]
        if not rows:
            return 0
        with self.conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO wss_book_updates (
                    token_id, instrument_id, market_id, sequence,
                    observed_at, received_at, source, is_snapshot, levels
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                rows,
            )
            return cursor.rowcount

    def record_metar(self, report: MetarReport) -> bool:
        row = self.conn.execute(
            """
            INSERT INTO metar_reports (
                station_icao, observed_at_utc, report_type, raw, temp_c,
                dewpoint_c, is_correction, source, fetched_at, raw_hash
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (station_icao, observed_at_utc, raw_hash) DO NOTHING
            RETURNING station_icao
            """,
            (
                report.station_icao,
                report.observed_at_utc,
                report.report_type,
                report.raw,
                report.temp_c,
                report.dewpoint_c,
                report.is_correction,
                report.source,
                datetime.now(UTC),
                payload_hash(report.raw),
            ),
        ).fetchone()
        return row is not None

    def metar_observations(
        self,
        station_icao: str,
        *,
        start: datetime,
        end: datetime,
        source: str = "iem_asos",
    ) -> tuple[MetarObservation, ...]:
        rows = self.conn.execute(
            """
            SELECT observed_at_utc, report_type, raw, temp_c, dewpoint_c,
                   is_correction
            FROM metar_reports
            WHERE station_icao = %s AND source = %s
              AND observed_at_utc >= %s AND observed_at_utc < %s
            ORDER BY observed_at_utc, raw_hash
            """,
            (station_icao, source, start, end),
        ).fetchall()
        observations: list[MetarObservation] = []
        for observed, report_type, raw, temp_c, dewpoint_c, is_correction in rows:
            try:
                parsed_type = ReportType(str(report_type).lower())
            except ValueError:
                parsed_type = ReportType.UNKNOWN
            observations.append(
                MetarObservation(
                    raw=raw,
                    station_icao=station_icao,
                    report_type=parsed_type,
                    observed_at_utc=observed,
                    temp_c=temp_c,
                    dewpoint_c=dewpoint_c,
                    is_correction=is_correction,
                    source=source,
                )
            )
        return tuple(observations)

    def record_health(
        self,
        source: str,
        *,
        last_ts: datetime | None,
        status: str,
        lag_s: int | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO data_health (source, last_ts, lag_s, status, updated_at)
            VALUES (%s, %s, %s, %s, now())
            ON CONFLICT (source) DO UPDATE SET
                last_ts = EXCLUDED.last_ts,
                lag_s = EXCLUDED.lag_s,
                status = EXCLUDED.status,
                updated_at = now()
            """,
            (source, last_ts, lag_s, status),
        )

    def counts(self) -> dict[str, int]:
        tables = (
            "metar_reports",
            "quote_ticks",
            "trade_ticks",
            "wss_book_updates",
            "engine_cycles",
        )
        return table_row_counts(self.conn, tables)
