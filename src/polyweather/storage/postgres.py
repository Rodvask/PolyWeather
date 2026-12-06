"""Postgres point-in-time store for Gamma catalogs and CLOB books.

The store is append-only for market snapshots and books. Event-market rows are
deduplicated by the event payload hash so a repeated fetch does not create a
new vintage.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from polyweather.data.clob import BookLevel, OrderBook, PricePoint
from polyweather.data.data_api import DataApiActivity, DataApiTrade
from polyweather.data.forecasts import ForecastRun
from polyweather.data.gamma import GammaEvent, GammaMarket, parse_gamma_event
from polyweather.data.metar import MetarReport
from polyweather.data.previous import PreviousDailyForecast
from polyweather.domain.labels import SettlementLabel
from polyweather.domain.models import (
    MetarObservation,
    QuoteTickRecord,
    ReportType,
    SettlementStatistic,
    TradeTickRecord,
    Unit,
    WssBookUpdateRecord,
)
from polyweather.domain.predictions import BracketPrediction, ModelVersion, PredictionRun
from polyweather.domain.settlement import temperature_for_unit
from polyweather.domain.shadow import (
    ShadowDecision,
    ShadowPnl,
    ShadowPosition,
    ShadowSettlement,
    position_mark_bid,
)
from polyweather.models.baseline import ForecastSample
from polyweather.storage import (
    MARKET_METADATA_FIELDS,
    catalog_metadata_hash,
    forecast_content_hash,
    payload_hash,
)

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


def market_metadata_hash(market: GammaMarket) -> str:
    """Return the hash of the stable market projection of a catalog vintage.

    It uses the same field set as the event-level ``catalog_metadata_hash``, so
    a new event vintage is created by exactly the market changes that also
    create a new market row.
    """
    return payload_hash({field: market.raw.get(field) for field in MARKET_METADATA_FIELDS})


def _database_unit(value: object) -> Unit:
    """Normalize the ``C``/``°C`` and ``F``/``°F`` spellings stored in Postgres."""
    normalized = str(value).replace("°", "").upper()
    if normalized not in {"C", "F"}:
        raise ValueError(f"unsupported temperature unit: {value!r}")
    return Unit(normalized)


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


def apply_migrations(conn: psycopg.Connection) -> None:
    """Apply unapplied SQL files in lexical order."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    conn.commit()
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

    def record_event(self, event: GammaEvent, observed_at: datetime) -> int:
        metadata_hash = catalog_metadata_hash(event)
        event_id = event.event_id or event.slug or metadata_hash
        row = self.conn.execute(
            """
            INSERT INTO event_snapshots (
                event_id, slug, observed_at, title, active, closed, neg_risk, raw,
                metadata_hash
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (event_id, metadata_hash) DO NOTHING
            RETURNING snapshot_id
            """,
            (
                event_id,
                event.slug or "",
                observed_at,
                event.title,
                event.active,
                event.closed,
                event.neg_risk,
                Jsonb(event.raw),
                metadata_hash,
            ),
        ).fetchone()
        if row is None:
            row = self.conn.execute(
                """
                SELECT snapshot_id FROM event_snapshots
                WHERE event_id = %s AND metadata_hash = %s
                """,
                (event_id, metadata_hash),
            ).fetchone()
        if row is None:
            raise RuntimeError(f"event snapshot disappeared: {event.slug}")
        return int(row[0])

    def record_market(self, event_snapshot_id: int, market: GammaMarket) -> int:
        """Insert a market snapshot only when its stable projection changed.

        Every new event vintage used to re-insert all of its markets, so
        ``market_snapshots`` grew with markets x event changes. The newest row
        of the same market is reused when the stable projection is unchanged; a
        changed projection still writes a new row tied to
        ``event_snapshot_id``, so the point-in-time readers that pick the newest
        row at or before ``as_of`` keep returning the state that was current at
        that time.
        """
        market_id = market.market_id or market.slug or ""
        metadata_hash = market_metadata_hash(market)
        tokens = market.token_ids
        row = self.conn.execute(
            """
            INSERT INTO market_snapshots (
                event_snapshot_id, market_id, event_slug, slug, condition_id, question,
                label, version, market_protocol, token_yes, token_no, tick_size,
                min_order_size, neg_risk, accepting_orders, closed, end_date,
                resolution_source, raw, metadata_hash
            )
            SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                   %s, %s, %s, %s, %s
            WHERE (
                SELECT newest.metadata_hash
                FROM market_snapshots newest
                WHERE newest.market_id = %s
                ORDER BY newest.snapshot_id DESC
                LIMIT 1
            ) IS DISTINCT FROM %s
            ON CONFLICT (event_snapshot_id, market_id) DO NOTHING
            RETURNING snapshot_id
            """,
            (
                event_snapshot_id,
                market_id,
                market.event_slug,
                market.slug,
                market.condition_id,
                market.question,
                market.label,
                market.version,
                market.market_protocol,
                tokens[0] if tokens else None,
                tokens[1] if len(tokens) > 1 else None,
                market.tick_size,
                market.min_order_size,
                market.neg_risk,
                market.accepting_orders,
                market.closed,
                market.end_date,
                market.resolution_source,
                Jsonb(market.raw),
                metadata_hash,
                market_id,
                metadata_hash,
            ),
        ).fetchone()
        if row is None:
            row = self.conn.execute(
                """
                SELECT snapshot_id FROM market_snapshots
                WHERE market_id = %s
                ORDER BY snapshot_id DESC
                LIMIT 1
                """,
                (market_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError(f"market snapshot disappeared: {market_id}")
        return int(row[0])

    def record_book(
        self,
        market_id: str,
        observed_at: datetime,
        book: OrderBook,
    ) -> bool:
        raw = {
            "token_id": book.token_id,
            "market": book.market,
            "bids": [{"price": str(level.price), "size": str(level.size)} for level in book.bids],
            "asks": [{"price": str(level.price), "size": str(level.size)} for level in book.asks],
            "tick_size": str(book.tick_size) if book.tick_size is not None else None,
            "min_order_size": (
                str(book.min_order_size) if book.min_order_size is not None else None
            ),
            "neg_risk": book.neg_risk,
            "timestamp": book.timestamp,
        }
        best_bid = book.best_bid
        best_ask = book.best_ask
        row = self.conn.execute(
            """
            INSERT INTO book_snapshots (
                market_id, token_id, observed_at, best_bid, best_ask, bid_size,
                ask_size, bids, asks, raw_hash
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (market_id, token_id, observed_at) DO NOTHING
            RETURNING book_id
            """,
            (
                market_id,
                book.token_id,
                observed_at,
                best_bid.price if best_bid else None,
                best_ask.price if best_ask else None,
                best_bid.size if best_bid else None,
                best_ask.size if best_ask else None,
                Jsonb(raw["bids"]),
                Jsonb(raw["asks"]),
                payload_hash(raw),
            ),
        ).fetchone()
        return row is not None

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

    def record_data_api_trades(self, records: Iterable[DataApiTrade]) -> int:
        rows = [
            (
                record.row_hash,
                record.condition_id,
                record.token_id,
                record.proxy_wallet,
                record.side,
                record.price,
                record.size,
                record.observed_at,
                record.transaction_hash,
                record.outcome_index,
                Jsonb(record.raw),
                datetime.now(UTC),
            )
            for record in records
        ]
        if not rows:
            return 0
        with self.conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO data_api_trades (
                    row_hash, condition_id, token_id, proxy_wallet, side,
                    price, size, observed_at, transaction_hash, outcome_index,
                    raw, fetched_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (row_hash) DO NOTHING
                """,
                rows,
            )
            return cursor.rowcount

    def record_data_api_activity(self, records: Iterable[DataApiActivity]) -> int:
        rows = [
            (
                record.row_hash,
                record.proxy_wallet,
                record.condition_id,
                record.token_id,
                record.activity_type,
                record.side,
                record.price,
                record.size,
                record.usdc_size,
                record.observed_at,
                record.transaction_hash,
                record.outcome_index,
                Jsonb(record.raw),
                datetime.now(UTC),
            )
            for record in records
        ]
        if not rows:
            return 0
        with self.conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO data_api_activity (
                    row_hash, proxy_wallet, condition_id, token_id, activity_type,
                    side, price, size, usdc_size, observed_at, transaction_hash,
                    outcome_index, raw, fetched_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (row_hash) DO NOTHING
                """,
                rows,
            )
            return cursor.rowcount

    def latest_quote_ticks(self, limit: int = 5) -> list[tuple[Any, ...]]:
        return list(
            self.conn.execute(
                """
                SELECT token_id, observed_at, bid_price, ask_price, bid_size, ask_size
                FROM quote_ticks
                ORDER BY observed_at DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        )

    def quote_window(
        self,
        token_id: str,
        *,
        start: datetime,
        end: datetime,
    ) -> list[tuple[datetime, Decimal, Decimal, Decimal, Decimal]]:
        """Return one executable top-of-book quote per timestamp in ``[start, end)``.

        The WSS table is append-only and can contain multiple rows sharing a
        timestamp. Keep the latest row by ``quote_id`` so a replay has strictly
        increasing timestamps, as Nautilus expects. Rows with missing prices or
        sizes, crossed prices, or non-positive sizes are not executable and
        are excluded.
        """
        return list(
            self.conn.execute(
                """
                WITH latest AS (
                    SELECT DISTINCT ON (observed_at)
                        observed_at, bid_price, ask_price, bid_size, ask_size
                    FROM quote_ticks
                    WHERE token_id = %s
                      AND observed_at >= %s
                      AND observed_at < %s
                      AND bid_price IS NOT NULL
                      AND ask_price IS NOT NULL
                      AND bid_size IS NOT NULL
                      AND ask_size IS NOT NULL
                      AND bid_price >= 0
                      AND ask_price > 0
                      AND ask_price <= 1
                      AND bid_price <= ask_price
                      AND bid_size > 0
                      AND ask_size > 0
                    ORDER BY observed_at, quote_id DESC
                )
                SELECT observed_at, bid_price, ask_price, bid_size, ask_size
                FROM latest
                ORDER BY observed_at
                """,
                (token_id, start, end),
            ).fetchall(),
        )

    def book_window(
        self,
        token_id: str,
        *,
        start: datetime,
        end: datetime,
    ) -> list[tuple[datetime, OrderBook]]:
        """Return full L2 snapshots in ``[start, end)``, one per timestamp.

        ``book_snapshots`` is append-only; keep the latest row per timestamp
        and require both sides so a replay can reconstruct a usable book.
        Callers should still skip crossed snapshots rather than trade through
        a bad capture.
        """
        rows = self.conn.execute(
            """
            WITH latest AS (
                SELECT DISTINCT ON (observed_at)
                    observed_at, bids, asks
                FROM book_snapshots
                WHERE token_id = %s
                  AND observed_at >= %s
                  AND observed_at < %s
                  AND jsonb_array_length(bids) > 0
                  AND jsonb_array_length(asks) > 0
                ORDER BY observed_at, book_id DESC
            )
            SELECT observed_at, bids, asks
            FROM latest
            ORDER BY observed_at
            """,
            (token_id, start, end),
        ).fetchall()

        def levels(raw: object) -> tuple[BookLevel, ...]:
            if not isinstance(raw, list):
                return ()
            return tuple(
                BookLevel(
                    price=Decimal(str(item["price"])),
                    size=Decimal(str(item["size"])),
                )
                for item in raw
                if isinstance(item, dict)
                and "price" in item
                and "size" in item
                and Decimal(str(item["size"])) > 0
            )

        return [
            (
                observed_at,
                OrderBook(
                    token_id=token_id,
                    market=None,
                    bids=levels(raw_bids),
                    asks=levels(raw_asks),
                    tick_size=None,
                    min_order_size=None,
                    neg_risk=None,
                    timestamp=None,
                ),
            )
            for observed_at, raw_bids, raw_asks in rows
        ]

    def latest_trade_ticks(self, limit: int = 5) -> list[tuple[Any, ...]]:
        return list(
            self.conn.execute(
                """
                SELECT token_id, observed_at, price, size, aggressor_side
                FROM trade_ticks
                ORDER BY observed_at DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        )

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

    def record_prices(
        self,
        token_id: str,
        market_id: str,
        points: Iterable[PricePoint],
        *,
        fidelity_min: int,
        source: str = "clob_prices_history",
    ) -> int:
        rows = [
            (
                token_id,
                market_id,
                datetime.fromtimestamp(point.timestamp, tz=UTC),
                point.price,
                fidelity_min,
                source,
            )
            for point in points
        ]
        if not rows:
            return 0
        with self.conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO price_history (
                    token_id, market_id, observed_at, price, fidelity_min, source
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (token_id, observed_at) DO NOTHING
                """,
                rows,
            )
            return cursor.rowcount

    def record_forecast(self, run: ForecastRun) -> int:
        content_hash = forecast_content_hash(run)
        row = self.conn.execute(
            """
            INSERT INTO forecast_runs (
                station_id, model, run_time, fetched_at, latitude, longitude,
                elevation, source, raw, content_hash
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (station_id, model, content_hash) DO NOTHING
            RETURNING run_id
            """,
            (
                run.station_id,
                run.model,
                run.run_time,
                run.fetched_at,
                run.latitude,
                run.longitude,
                run.elevation,
                run.source,
                Jsonb(run.raw),
                content_hash,
            ),
        ).fetchone()
        if row is None:
            row = self.conn.execute(
                """
                SELECT run_id FROM forecast_runs
                WHERE station_id = %s AND model = %s AND content_hash = %s
                """,
                (run.station_id, run.model, content_hash),
            ).fetchone()
        if row is None:
            raise RuntimeError(f"forecast run disappeared: {run.station_id}/{run.model}")
        run_id = int(row[0])
        if run.values:
            with self.conn.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO forecast_values (
                        run_id, variable, member, valid_time, value, unit
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (run_id, variable, member, valid_time) DO NOTHING
                    """,
                    [
                        (
                            run_id,
                            value.variable,
                            value.member,
                            value.valid_time,
                            value.value,
                            value.unit,
                        )
                        for value in run.values
                    ],
                )
        return run_id

    def record_prediction_run(
        self,
        run: PredictionRun,
        predictions: Iterable[BracketPrediction],
    ) -> int:
        """Append a run and its bracket rows; repeated identical runs are a no-op."""
        rows = list(predictions)
        with self.conn.cursor() as cursor:
            inserted = cursor.execute(
                """
                INSERT INTO prediction_runs (
                    as_of, data_cutoff, target_date, model, model_version,
                    lead_days, min_samples, confidence, config_hash, config
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (
                    as_of, target_date, model, model_version, lead_days,
                    data_cutoff, config_hash
                ) DO NOTHING
                RETURNING run_id
                """,
                (
                    run.as_of,
                    run.data_cutoff,
                    run.target_date,
                    run.model,
                    run.model_version,
                    run.lead_days,
                    run.min_samples,
                    run.confidence,
                    run.config_hash,
                    Jsonb(run.config),
                ),
            ).fetchone()
            if inserted is None:
                inserted = cursor.execute(
                    """
                    SELECT run_id
                    FROM prediction_runs
                    WHERE as_of = %s AND target_date = %s AND model = %s
                      AND model_version = %s AND lead_days = %s
                      AND data_cutoff = %s AND config_hash = %s
                    """,
                    (
                        run.as_of,
                        run.target_date,
                        run.model,
                        run.model_version,
                        run.lead_days,
                        run.data_cutoff,
                        run.config_hash,
                    ),
                ).fetchone()
            if inserted is None:
                raise RuntimeError(
                    f"prediction run disappeared: {run.model}/{run.target_date}",
                )
            run_id = int(inserted[0])
            if rows:
                cursor.executemany(
                    """
                    INSERT INTO bracket_predictions (
                        run_id, station_id, statistic, event_id, event_slug,
                        market_id, condition_id, yes_token, bracket_label,
                        bracket_kind, bracket_low, bracket_high, bracket_unit,
                        forecast_f, probability, probability_lcb, probability_ucb,
                        market_price, market_price_source, market_price_observed_at,
                        edge, edge_lcb, features_hash
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (
                        run_id, station_id, statistic, market_id, bracket_label
                    ) DO NOTHING
                    """,
                    [
                        (
                            run_id,
                            prediction.station_id,
                            prediction.statistic.value,
                            prediction.event_id,
                            prediction.event_slug,
                            prediction.market_id,
                            prediction.condition_id,
                            prediction.yes_token,
                            prediction.bracket.label,
                            prediction.bracket.kind.value,
                            prediction.bracket.low,
                            prediction.bracket.high,
                            prediction.bracket.unit.value,
                            prediction.forecast_f,
                            prediction.probability,
                            prediction.probability_lcb,
                            prediction.probability_ucb,
                            prediction.market_price,
                            prediction.market_price_source,
                            prediction.market_price_observed_at,
                            prediction.edge,
                            prediction.edge_lcb,
                            prediction.features_hash,
                        )
                        for prediction in rows
                    ],
                )
        return run_id

    def record_shadow_decisions(self, decisions: Iterable[ShadowDecision]) -> int:
        """Append paper decisions; identical run/config rows are a no-op."""
        inserted = 0
        with self.conn.cursor() as cursor:
            for decision in decisions:
                row = cursor.execute(
                    """
                    INSERT INTO shadow_decisions (
                        run_id, prediction_id, config_hash, config, event_id,
                        station_id, statistic, market_id, yes_token, bracket_label,
                        probability, probability_lcb, book_observed_at, best_ask,
                        fill_shares, fill_average_price, fill_notional, fill_fee,
                        fee_per_share, net_edge, decision, drift_multiplier,
                        drift_reason, side
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (run_id, prediction_id, config_hash) DO NOTHING
                    RETURNING decision_id
                    """,
                    (
                        decision.run_id,
                        decision.prediction_id,
                        decision.config_hash,
                        Jsonb(decision.config),
                        decision.event_id,
                        decision.station_id,
                        decision.statistic,
                        decision.market_id,
                        decision.yes_token,
                        decision.bracket_label,
                        decision.probability,
                        decision.probability_lcb,
                        decision.book_observed_at,
                        decision.best_ask,
                        decision.fill_shares,
                        decision.fill_average_price,
                        decision.fill_notional,
                        decision.fill_fee,
                        decision.fee_per_share,
                        decision.net_edge,
                        decision.decision,
                        decision.drift_multiplier,
                        decision.drift_reason,
                        decision.side,
                    ),
                ).fetchone()
                if row is not None:
                    inserted += 1
        return inserted

    def settle_shadow_decisions(self, settlements: Iterable[ShadowSettlement]) -> int:
        """Set outcomes and P&L, or reconcile a revised settlement label.

        The update is idempotent: an unchanged settlement (same outcome,
        label id and label availability time) writes nothing. A different
        label id, result or timestamp updates the row, so a CLI/METAR revision
        cannot leave stale paper P&L or a wall-clock timestamp behind.
        """
        settled = 0
        with self.conn.cursor() as cursor:
            for settlement in settlements:
                settled += cursor.execute(
                    """
                    UPDATE shadow_decisions
                    SET outcome = %s, pnl = %s, settled_at = %s,
                        settlement_label_id = %s
                    WHERE decision_id = %s
                      AND (
                          outcome IS DISTINCT FROM %s
                          OR settlement_label_id IS DISTINCT FROM %s
                          OR settled_at IS DISTINCT FROM %s
                      )
                    """,
                    (
                        settlement.outcome,
                        settlement.pnl,
                        settlement.settled_at,
                        settlement.label_id,
                        settlement.decision_id,
                        settlement.outcome,
                        settlement.label_id,
                        settlement.settled_at,
                    ),
                ).rowcount
        return settled

    def shadow_portfolio(
        self,
        *,
        as_of: datetime,
        run_id: int | None = None,
        exclude_run_id: int | None = None,
    ) -> tuple[list[ShadowPosition], list[ShadowPnl]]:
        """Return paper state reconstructed at ``as_of``.

        A BUY is open at the cutoff when its fill was observed by then and it
        had not settled yet. A position settled after the cutoff is therefore
        included at cost, while only settlements at or before the cutoff
        contribute realized P&L. ``run_id`` is an optional filter for tests and
        single-run diagnostics; ``exclude_run_id`` omits the run being
        preflighted so its own hypothetical fills are not double-counted. Open
        positions use the fill notional (not fee) to match the risk gate. The
        portfolio keeps at most one decision per event: a realized decision
        wins over an open duplicate, then the earliest decision.
        """
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        chosen = """
            WITH candidates AS (
                SELECT
                    d.decision_id,
                    r.target_date,
                    d.station_id,
                    d.statistic,
                    d.event_id,
                    d.yes_token,
                    d.fill_shares,
                    d.fill_fee,
                    d.fill_notional,
                    d.settled_at,
                    d.pnl,
                    d.side,
                    coalesce(
                        d.event_id,
                        d.station_id || '|' || d.statistic || '|' || r.target_date::text
                    ) AS event_key
                FROM shadow_decisions d
                JOIN prediction_runs r ON r.run_id = d.run_id
                WHERE d.decision = 'BUY'
                  AND d.book_observed_at <= %s
                  AND (%s::bigint IS NULL OR d.run_id = %s)
                  AND (%s::bigint IS NULL OR d.run_id <> %s)
            ),
            chosen AS (
                SELECT DISTINCT ON (event_key)
                    *,
                    CASE
                        WHEN settled_at IS NOT NULL
                         AND pnl IS NOT NULL
                         AND settled_at <= %s
                        THEN 1 ELSE 0
                    END AS realized
                FROM candidates
                ORDER BY event_key, realized DESC, decision_id
            )
        """
        positions = self.conn.execute(
            chosen
            + """
            SELECT c.target_date, c.station_id, c.statistic, c.event_id,
                   c.fill_notional, c.decision_id, c.yes_token,
                   c.fill_shares, c.fill_fee, c.side, b.best_bid, b.best_ask,
                   b.observed_at
            FROM chosen c
            LEFT JOIN LATERAL (
                SELECT bs.best_bid, bs.best_ask, bs.observed_at
                FROM book_snapshots bs
                WHERE bs.token_id = c.yes_token
                  AND c.yes_token IS NOT NULL
                  AND bs.observed_at <= %s
                ORDER BY bs.observed_at DESC
                LIMIT 1
            ) b ON TRUE
            WHERE c.realized = 0
            ORDER BY c.target_date, c.station_id, c.statistic,
                     c.event_id NULLS LAST, c.decision_id
            """,
            (as_of, run_id, run_id, exclude_run_id, exclude_run_id, as_of, as_of),
        ).fetchall()
        settled = self.conn.execute(
            chosen
            + """
            SELECT settled_at, pnl
            FROM chosen
            WHERE realized = 1
            ORDER BY settled_at, decision_id
            """,
            (as_of, run_id, run_id, exclude_run_id, exclude_run_id, as_of),
        ).fetchall()
        return (
            [
                ShadowPosition(
                    target_date=row[0],
                    station_id=str(row[1]),
                    statistic=str(row[2]),
                    event_id=None if row[3] is None else str(row[3]),
                    notional=float(row[4]),
                    decision_id=int(row[5]),
                    token_id=None if row[6] is None else str(row[6]),
                    shares=float(row[7]),
                    fee=float(row[8]),
                    mark_bid=position_mark_bid(
                        side=str(row[9]),
                        best_bid=row[10],
                        best_ask=row[11],
                    ),
                    mark_observed_at=row[12],
                )
                for row in positions
            ],
            [ShadowPnl(settled_at=row[0], pnl=float(row[1])) for row in settled],
        )

    def model_version_sha256(self, model_version: str) -> str | None:
        row = self.conn.execute(
            "SELECT artifact_sha256 FROM model_versions WHERE model_version = %s",
            (model_version,),
        ).fetchone()
        return None if row is None else str(row[0])

    def model_version_cutoff(self, model_version: str) -> date | None:
        row = self.conn.execute(
            "SELECT data_cutoff FROM model_versions WHERE model_version = %s",
            (model_version,),
        ).fetchone()
        return None if row is None else row[0]

    def latest_label_date(
        self,
        *,
        source: str = "metar_routine",
        input_source: str = "iem_asos",
    ) -> date | None:
        row = self.conn.execute(
            """
            SELECT max(date_local)
            FROM settlement_labels
            WHERE source = %s AND input_source = %s
            """,
            (source, input_source),
        ).fetchone()
        return None if row is None or row[0] is None else row[0]

    def prediction_run_exists(
        self,
        *,
        target_date: date,
        model: str,
        model_version: str,
        lead_days: int,
    ) -> bool:
        row = self.conn.execute(
            """
            SELECT 1
            FROM prediction_runs r
            WHERE r.target_date = %s AND r.model = %s AND r.model_version = %s
              AND r.lead_days = %s
              AND EXISTS (
                  SELECT 1 FROM bracket_predictions p WHERE p.run_id = r.run_id
              )
            LIMIT 1
            """,
            (target_date, model, model_version, lead_days),
        ).fetchone()
        return row is not None

    def record_model_evaluation(
        self,
        *,
        model_version: str,
        window_start: date,
        window_end: date,
        n_ladders: int,
        n_brackets: int,
        brier: float,
        logloss: float,
        top1: float,
        is_best: bool,
        promote: bool,
        current_champion: str | None,
        reason: str,
        n_decisions: int = 0,
        n_orders: int = 0,
        n_filled: int = 0,
        n_settled: int = 0,
        notional: float = 0.0,
        fees: float = 0.0,
        net_pnl: float = 0.0,
        wins: int = 0,
        roi: float = 0.0,
        fill_rate: float = 0.0,
        avg_slippage: float = 0.0,
        evaluated_at: datetime | None = None,
    ) -> None:
        """Append one immutable forward-evaluation snapshot for a model version."""
        self.conn.execute(
            """
            INSERT INTO model_evaluations (
                model_version, window_start, window_end, n_ladders, n_brackets,
                brier, logloss, top1, is_best, promote, current_champion, reason,
                n_decisions, n_orders, n_filled, n_settled, notional, fees,
                net_pnl, wins, roi, fill_rate, avg_slippage, evaluated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (model_version, window_start, window_end, evaluated_at)
            DO NOTHING
            """,
            (
                model_version,
                window_start,
                window_end,
                n_ladders,
                n_brackets,
                brier,
                logloss,
                top1,
                is_best,
                promote,
                current_champion,
                reason,
                n_decisions,
                n_orders,
                n_filled,
                n_settled,
                notional,
                fees,
                net_pnl,
                wins,
                roi,
                fill_rate,
                avg_slippage,
                evaluated_at or datetime.now(UTC),
            ),
        )

    def record_drift_report(
        self,
        payload: dict[str, Any],
        *,
        report_hash: str,
    ) -> tuple[int, bool]:
        """Append one complete/filtered drift snapshot; idempotent by hash."""
        if not report_hash:
            raise ValueError("report_hash cannot be empty")
        try:
            generated_at = datetime.fromisoformat(str(payload["generated_at"]))
            start = date.fromisoformat(str(payload["start"]))
            end = date.fromisoformat(str(payload["end"]))
            complete = payload["complete"]
            filters = payload["filters"]
            windows = payload["windows"]
            thresholds = payload["thresholds"]
            summary = payload["summary"]
            scopes = payload["scopes"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid drift report payload") from exc
        if generated_at.tzinfo is None:
            raise ValueError("generated_at must be timezone-aware")
        if not isinstance(complete, bool):
            raise ValueError("complete must be boolean")
        if not all(isinstance(item, dict) for item in (filters, windows, thresholds, summary)):
            raise ValueError("drift report metadata must be objects")
        if start > end:
            raise ValueError("start must be on or before end")
        if not isinstance(scopes, list):
            raise ValueError("scopes must be a list")

        row = self.conn.execute(
            """
            INSERT INTO drift_reports (
                report_hash, generated_at, start_date, end_date, complete,
                filters, windows, thresholds, summary
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (report_hash) DO NOTHING
            RETURNING report_id
            """,
            (
                report_hash,
                generated_at,
                start,
                end,
                complete,
                Jsonb(filters),
                Jsonb(windows),
                Jsonb(thresholds),
                Jsonb(summary),
            ),
        ).fetchone()
        if row is None:
            existing = self.conn.execute(
                "SELECT report_id FROM drift_reports WHERE report_hash = %s",
                (report_hash,),
            ).fetchone()
            if existing is None:
                raise RuntimeError("drift report disappeared after conflict")
            return int(existing[0]), False

        report_id = int(row[0])
        for scope in scopes:
            if not isinstance(scope, dict):
                raise ValueError("drift scope must be an object")
            try:
                station_id = str(scope["station_id"])
                model = str(scope["model"])
                lead_days = int(scope["lead_days"])
                statistic = str(scope["statistic"])
                status = str(scope["status"])
                risk_multiplier = float(scope["risk_multiplier"])
                reason = str(scope["reason"])
                recent = scope["recent"]
                reference = scope["reference"]
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"invalid drift scope: {scope!r}") from exc
            if lead_days < 1:
                raise ValueError("drift scope lead_days must be positive")
            if not 0.0 <= risk_multiplier <= 1.0:
                raise ValueError("drift scope risk_multiplier out of range")
            if not isinstance(recent, dict) or not isinstance(reference, dict):
                raise ValueError("drift scope window stats must be objects")
            self.conn.execute(
                """
                INSERT INTO drift_scopes (
                    report_id, station_id, model, lead_days, statistic, status,
                    risk_multiplier, reason, recent, reference, mae_ratio,
                    mae_delta_f, bias_shift_f, bias_worsening_f
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    report_id,
                    station_id,
                    model,
                    lead_days,
                    statistic,
                    status,
                    risk_multiplier,
                    reason,
                    Jsonb(recent),
                    Jsonb(reference),
                    None if scope.get("mae_ratio") is None else float(scope["mae_ratio"]),
                    None if scope.get("mae_delta_f") is None else float(scope["mae_delta_f"]),
                    None if scope.get("bias_shift_f") is None else float(scope["bias_shift_f"]),
                    None
                    if scope.get("bias_worsening_f") is None
                    else float(scope["bias_worsening_f"]),
                ),
            )
        return report_id, True

    def latest_complete_drift_report(
        self,
        *,
        as_of: date,
        max_age_days: int,
    ) -> tuple[dict[str, Any], str] | None:
        """Latest complete, PIT-safe snapshot within the freshness bound."""
        if max_age_days < 0:
            raise ValueError("max_age_days must be non-negative")
        earliest = as_of - timedelta(days=max_age_days)
        row = self.conn.execute(
            """
            SELECT report_id, report_hash, generated_at, start_date, end_date,
                   complete, filters, windows, thresholds, summary
            FROM drift_reports
            WHERE complete
              AND end_date < %s
              AND end_date >= %s
            ORDER BY end_date DESC, generated_at DESC, report_id DESC
            LIMIT 1
            """,
            (as_of, earliest),
        ).fetchone()
        if row is None:
            return None
        (
            report_id,
            report_hash,
            generated_at,
            start,
            end,
            complete,
            filters,
            windows,
            thresholds,
            summary,
        ) = row
        scope_rows = self.conn.execute(
            """
            SELECT station_id, model, lead_days, statistic, status,
                   risk_multiplier, reason, recent, reference, mae_ratio,
                   mae_delta_f, bias_shift_f, bias_worsening_f
            FROM drift_scopes
            WHERE report_id = %s
            ORDER BY station_id, model, lead_days, statistic
            """,
            (report_id,),
        ).fetchall()
        scopes = [
            {
                "station_id": station_id,
                "model": model,
                "lead_days": int(lead_days),
                "statistic": statistic,
                "status": status,
                "risk_multiplier": float(risk_multiplier),
                "reason": reason,
                "recent": recent,
                "reference": reference,
                "mae_ratio": mae_ratio,
                "mae_delta_f": mae_delta_f,
                "bias_shift_f": bias_shift_f,
                "bias_worsening_f": bias_worsening_f,
            }
            for (
                station_id,
                model,
                lead_days,
                statistic,
                status,
                risk_multiplier,
                reason,
                recent,
                reference,
                mae_ratio,
                mae_delta_f,
                bias_shift_f,
                bias_worsening_f,
            ) in scope_rows
        ]
        payload = {
            "generated_at": generated_at.isoformat(),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "complete": bool(complete),
            "filters": filters,
            "windows": windows,
            "thresholds": thresholds,
            "summary": summary,
            "scopes": scopes,
        }
        return payload, str(report_hash)

    def record_model_version(self, model: ModelVersion) -> None:
        """Register an immutable model artifact, rejecting a version reuse."""
        inserted = self.conn.execute(
            """
            INSERT INTO model_versions (
                model_version, model_family, data_cutoff, config_hash, config,
                artifact_path, artifact_sha256
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (model_version) DO NOTHING
            RETURNING model_version
            """,
            (
                model.model_version,
                model.model_family,
                model.data_cutoff,
                model.config_hash,
                Jsonb(model.config),
                model.artifact_path,
                model.artifact_sha256,
            ),
        ).fetchone()
        if inserted is not None:
            return
        existing = self.conn.execute(
            """
            SELECT artifact_sha256, config_hash
            FROM model_versions
            WHERE model_version = %s
            """,
            (model.model_version,),
        ).fetchone()
        if existing is None:
            raise RuntimeError(f"model version disappeared: {model.model_version}")
        if str(existing[0]) != model.artifact_sha256 or str(existing[1]) != model.config_hash:
            raise ValueError(
                f"model_version {model.model_version!r} already exists with a different artifact",
            )

    def record_label(self, label: SettlementLabel) -> bool:
        """Insert a label revision, or return False when the latest is unchanged.

        Revisions make label corrections visible at their actual ingestion time,
        which point-in-time backtests need. The advisory lock serializes writers
        for the same label identity within their transactions.
        """
        identity = (
            label.station_id,
            label.date_local,
            label.statistic.value,
            label.source.value,
            label.input_source,
            label.parser_version,
        )
        self.conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (":".join(map(str, identity)),),
        )
        latest = self.conn.execute(
            """
            SELECT revision, value, unit, bracket, report_count, routine_report_count
            FROM settlement_labels
            WHERE station_id = %s AND date_local = %s AND statistic = %s
              AND source = %s AND input_source = %s AND parser_version = %s
            ORDER BY revision DESC
            LIMIT 1
            """,
            identity,
        ).fetchone()
        revision = 1
        if latest is not None:
            current = (
                latest[1],
                str(latest[2]),
                latest[3],
                latest[4],
                latest[5],
            )
            incoming = (
                label.value,
                label.unit.value,
                label.bracket,
                label.report_count,
                label.routine_report_count,
            )
            if current == incoming:
                return False
            revision = latest[0] + 1
        row = self.conn.execute(
            """
            INSERT INTO settlement_labels (
                station_id, date_local, statistic, source, input_source, value,
                unit, bracket, report_count, routine_report_count, parser_version,
                revision
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (
                station_id, date_local, statistic, source, input_source,
                parser_version, revision
            ) DO NOTHING
            RETURNING label_id
            """,
            (
                label.station_id,
                label.date_local,
                label.statistic.value,
                label.source.value,
                label.input_source,
                label.value,
                label.unit.value,
                label.bracket,
                label.report_count,
                label.routine_report_count,
                label.parser_version,
                revision,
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

    def record_previous_daily(self, forecasts: Iterable[PreviousDailyForecast]) -> int:
        rows = list(forecasts)
        if not rows:
            return 0
        cursor = self.conn.cursor()
        cursor.executemany(
            """
            INSERT INTO previous_daily_forecasts (
                station_id, model, lead_days, date_local, statistic, value,
                unit, hour_count, source, fetched_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (
                station_id, model, lead_days, date_local, statistic
            ) DO NOTHING
            """,
            [
                (
                    forecast.station_id,
                    forecast.model,
                    forecast.lead_days,
                    forecast.date_local,
                    forecast.statistic.value,
                    forecast.value,
                    forecast.unit,
                    forecast.hour_count,
                    forecast.source,
                    forecast.fetched_at,
                )
                for forecast in rows
            ],
        )
        return max(cursor.rowcount, 0)

    def latest_events(self, *, active: bool = True) -> tuple[GammaEvent, ...]:
        rows = self.conn.execute(
            """
            SELECT DISTINCT ON (event_id) raw
            FROM event_snapshots
            WHERE active = %s
            ORDER BY event_id, observed_at DESC
            """,
            (active,),
        ).fetchall()
        return tuple(parse_gamma_event(raw) for (raw,) in rows)

    def latest_price(
        self,
        token_id: str,
        *,
        as_of: datetime | None = None,
    ) -> tuple[datetime, Decimal] | None:
        """Return the last observed YES-token price at or before ``as_of``."""
        if as_of is None:
            row = self.conn.execute(
                """
                SELECT observed_at, price
                FROM price_history
                WHERE token_id = %s
                ORDER BY observed_at DESC
                LIMIT 1
                """,
                (token_id,),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT observed_at, price
                FROM price_history
                WHERE token_id = %s AND observed_at <= %s
                ORDER BY observed_at DESC
                LIMIT 1
                """,
                (token_id, as_of),
            ).fetchone()
        if row is None:
            return None
        return row[0], Decimal(row[1])

    def latest_label(
        self,
        *,
        station_id: str,
        date_local: date,
        statistic: SettlementStatistic,
        source: str = "metar_routine",
    ) -> tuple[Decimal, Unit, str] | None:
        """Return the latest settlement ``(value, unit, bracket)`` for one key."""
        row = self.conn.execute(
            """
            SELECT value, unit, bracket
            FROM settlement_labels
            WHERE station_id = %s AND date_local = %s AND statistic = %s
              AND source = %s
            ORDER BY computed_at DESC, revision DESC, label_id DESC
            LIMIT 1
            """,
            (station_id, date_local, statistic.value, source),
        ).fetchone()
        if row is None:
            return None
        return Decimal(row[0]), _database_unit(row[1]), str(row[2])

    def deterministic_forecast_value(
        self,
        *,
        station_id: str,
        date_local: date,
        statistic: SettlementStatistic,
        model: str,
        lead_days: int,
    ) -> tuple[Decimal, Unit] | None:
        """Return the most recently archived forecast for one model/lead."""
        row = self.conn.execute(
            """
            SELECT value, unit
            FROM previous_daily_forecasts
            WHERE station_id = %s AND date_local = %s AND statistic = %s
              AND model = %s AND lead_days = %s
            ORDER BY fetched_at DESC
            LIMIT 1
            """,
            (station_id, date_local, statistic.value, model, lead_days),
        ).fetchone()
        if row is None:
            return None
        return Decimal(row[0]), _database_unit(row[1])

    def latest_book_quote(
        self,
        token_id: str,
        *,
        as_of: datetime | None = None,
    ) -> tuple[Decimal | None, Decimal | None, datetime] | None:
        if as_of is None:
            row = self.conn.execute(
                """
                SELECT best_bid, best_ask, observed_at
                FROM book_snapshots
                WHERE token_id = %s
                ORDER BY observed_at DESC
                LIMIT 1
                """,
                (token_id,),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT best_bid, best_ask, observed_at
                FROM book_snapshots
                WHERE token_id = %s AND observed_at <= %s
                ORDER BY observed_at DESC
                LIMIT 1
                """,
                (token_id, as_of),
            ).fetchone()
        if row is None:
            return None
        return row[0], row[1], row[2]

    def latest_book(
        self,
        token_id: str,
        *,
        as_of: datetime | None = None,
    ) -> tuple[datetime, OrderBook] | None:
        """Return the latest stored full book at or before ``as_of``."""
        if as_of is None:
            row = self.conn.execute(
                """
                SELECT b.market_id, b.observed_at, b.bids, b.asks,
                       m.tick_size, m.min_order_size, m.neg_risk
                FROM book_snapshots b
                LEFT JOIN LATERAL (
                    SELECT ms.tick_size, ms.min_order_size, ms.neg_risk
                    FROM market_snapshots ms
                    JOIN event_snapshots es ON es.snapshot_id = ms.event_snapshot_id
                    WHERE ms.market_id = b.market_id
                    ORDER BY es.observed_at DESC, ms.snapshot_id DESC
                    LIMIT 1
                ) m ON TRUE
                WHERE b.token_id = %s
                ORDER BY b.observed_at DESC
                LIMIT 1
                """,
                (token_id,),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT b.market_id, b.observed_at, b.bids, b.asks,
                       m.tick_size, m.min_order_size, m.neg_risk
                FROM book_snapshots b
                LEFT JOIN LATERAL (
                    SELECT ms.tick_size, ms.min_order_size, ms.neg_risk
                    FROM market_snapshots ms
                    JOIN event_snapshots es ON es.snapshot_id = ms.event_snapshot_id
                    WHERE ms.market_id = b.market_id
                      AND es.observed_at <= %s
                    ORDER BY es.observed_at DESC, ms.snapshot_id DESC
                    LIMIT 1
                ) m ON TRUE
                WHERE b.token_id = %s AND b.observed_at <= %s
                ORDER BY b.observed_at DESC
                LIMIT 1
                """,
                (as_of, token_id, as_of),
            ).fetchone()
        if row is None:
            return None
        market_id, observed_at, raw_bids, raw_asks, tick_size, min_order_size, neg_risk = row

        def levels(raw: object) -> tuple[BookLevel, ...]:
            if not isinstance(raw, list):
                return ()
            return tuple(
                BookLevel(
                    price=Decimal(str(item["price"])),
                    size=Decimal(str(item["size"])),
                )
                for item in raw
                if isinstance(item, dict) and "price" in item and "size" in item
            )

        return (
            observed_at,
            OrderBook(
                token_id=token_id,
                market=market_id,
                bids=levels(raw_bids),
                asks=levels(raw_asks),
                tick_size=tick_size,
                min_order_size=min_order_size,
                neg_risk=neg_risk,
                timestamp=None,
            ),
        )

    def training_samples(
        self,
        *,
        model: str | None = None,
        lead_days: int | None = None,
        start: date | None = None,
        end: date | None = None,
        source: str = "metar_routine",
        input_source: str = "iem_asos",
        label_as_of: datetime | None = None,
    ) -> tuple[ForecastSample, ...]:
        """Join archived deterministic forecasts with daily settlement labels.

        ``label_as_of`` selects the label revision available at that time,
        which is required for point-in-time model evaluation. Without it the
        latest revision is used (normal production training).
        """
        if label_as_of is not None and label_as_of.tzinfo is None:
            raise ValueError("label_as_of must be timezone-aware")
        clauses = [
            "l.statistic = p.statistic",
            "p.unit IN ('°C', 'C')",
        ]
        label_filter = ""
        params: list[Any] = [source, input_source]
        if label_as_of is not None:
            label_filter = "AND computed_at <= %s"
            params.append(label_as_of)
        if model is not None:
            clauses.append("p.model = %s")
            params.append(model)
        if lead_days is not None:
            clauses.append("p.lead_days = %s")
            params.append(lead_days)
        if start is not None:
            clauses.append("l.date_local >= %s")
            params.append(start)
        if end is not None:
            clauses.append("l.date_local <= %s")
            params.append(end)
        rows = self.conn.execute(
            f"""
            WITH latest_labels AS (
                SELECT DISTINCT ON (station_id, date_local, statistic)
                    station_id, date_local, statistic, value, unit
                FROM settlement_labels
                WHERE source = %s AND input_source = %s
                  {label_filter}
                ORDER BY station_id, date_local, statistic,
                         computed_at DESC, revision DESC, label_id DESC
            )
            SELECT l.station_id, l.date_local, l.statistic, p.model, p.lead_days,
                   p.value, l.value, l.unit
            FROM latest_labels l
            JOIN previous_daily_forecasts p
              ON p.station_id = l.station_id
             AND p.date_local = l.date_local
             AND p.statistic = l.statistic
            WHERE {" AND ".join(clauses)}
            ORDER BY l.date_local, l.station_id, p.model, p.lead_days
            """,
            params,
        ).fetchall()
        samples: list[ForecastSample] = []
        for (
            station_id,
            date_local,
            statistic,
            forecast_model,
            forecast_lead,
            forecast_value,
            observed,
            observed_unit,
        ) in rows:
            if str(observed_unit) not in {"F", "°F"}:
                continue
            samples.append(
                ForecastSample(
                    station_id=station_id,
                    date_local=date_local,
                    statistic=SettlementStatistic(str(statistic)),
                    model=str(forecast_model),
                    lead_days=int(forecast_lead),
                    forecast_f=temperature_for_unit(Decimal(forecast_value), Unit.F),
                    observed_f=Decimal(observed),
                )
            )
        return tuple(samples)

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
            "event_snapshots",
            "market_snapshots",
            "book_snapshots",
            "metar_reports",
            "price_history",
            "forecast_runs",
            "forecast_values",
            "previous_daily_forecasts",
            "settlement_labels",
            "quote_ticks",
            "trade_ticks",
            "wss_book_updates",
            "data_api_trades",
            "data_api_activity",
            "shadow_decisions",
        )
        return table_row_counts(self.conn, tables)

    def latest_books(self, limit: int = 5) -> list[tuple[Any, ...]]:
        return list(
            self.conn.execute(
                """
                SELECT market_id, token_id, observed_at, best_bid, best_ask
                FROM book_snapshots
                ORDER BY observed_at DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        )
