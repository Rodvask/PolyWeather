#!/usr/bin/env python
"""Report forward-test coverage without scoring the blind holdout.

The active forward lock defines the epoch start. This script counts persisted
predictions, settled label keys that match a predicted station/statistic pair,
ensemble snapshots, and L2 books for targets on or after the lock. It also
separates persisted market prices from the latest stored book sides: a
one-sided book cannot produce a mid, and its NO book is complementary rather
than an independent two-sided quote. It
deliberately never selects label values or computes Brier/log loss, so running
it cannot leak holdout performance into model selection.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

from polyweather.models.evaluation import FORWARD_TEST_START
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_LOCK = Path("docs/forward-lock-2026-12-06.json")


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _lock_start(path: Path) -> date:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("forward lock must be a JSON object")
    raw = payload.get("forward_start")
    if not raw:
        raise ValueError("forward lock has no forward_start")
    return date.fromisoformat(str(raw))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--start",
        type=_date,
        default=None,
        help="first target date (default: the lock's forward_start)",
    )
    parser.add_argument("--end", type=_date, default=date.today())
    parser.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    try:
        lock_start = _lock_start(args.lock)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    if args.start is None:
        args.start = lock_start
        # A new epoch may start tomorrow; report its empty first day.
        args.end = max(args.end, args.start)
    if args.start < FORWARD_TEST_START:
        parser.error(
            f"--start must be >= blind split {FORWARD_TEST_START.isoformat()}"
        )
    if args.end < args.start:
        parser.error("--end must be on or after --start")

    with PostgresStore(args.dsn) as store:
        targets = store.conn.execute(
            """
            SELECT r.target_date,
                   count(DISTINCT r.run_id) AS runs,
                   count(DISTINCT r.model_version) AS versions,
                   count(p.prediction_id) AS predictions,
                   count(DISTINCT p.station_id) AS stations,
                   count(DISTINCT (p.station_id, p.statistic)) AS pairs,
                   min(r.as_of) AS first_as_of,
                   max(r.as_of) AS last_as_of
            FROM prediction_runs r
            JOIN bracket_predictions p ON p.run_id = r.run_id
            WHERE r.target_date >= %s AND r.target_date <= %s
            GROUP BY r.target_date
            ORDER BY r.target_date
            """,
            (args.start, args.end),
        ).fetchall()
        labels = dict(
            store.conn.execute(
                """
                SELECT l.date_local, count(DISTINCT (l.station_id, l.statistic))
                FROM settlement_labels l
                JOIN (
                    SELECT DISTINCT r.target_date, p.station_id, p.statistic
                    FROM prediction_runs r
                    JOIN bracket_predictions p ON p.run_id = r.run_id
                    WHERE r.target_date >= %s AND r.target_date <= %s
                ) p
                  ON p.target_date = l.date_local
                 AND p.station_id = l.station_id
                 AND p.statistic = l.statistic
                WHERE l.date_local >= %s AND l.date_local <= %s
                  AND l.source IN ('nws_cli', 'metar_routine')
                GROUP BY l.date_local
                """,
                (args.start, args.end, args.start, args.end),
            ).fetchall(),
        )
        forecast = store.conn.execute(
            """
            SELECT count(*), count(DISTINCT station_id), count(DISTINCT model),
                   min(fetched_at), max(fetched_at)
            FROM forecast_runs
            WHERE fetched_at >= %s
            """,
            (datetime.combine(args.start, datetime.min.time(), tzinfo=UTC),),
        ).fetchone()
        books = store.conn.execute(
            """
            SELECT count(*), min(observed_at), max(observed_at)
            FROM book_snapshots
            WHERE observed_at >= %s
            """,
            (datetime.combine(args.start, datetime.min.time(), tzinfo=UTC),),
        ).fetchone()
        market = store.conn.execute(
            """
            SELECT r.target_date,
                   count(p.prediction_id) AS predictions,
                   count(p.market_price) AS market_prices,
                   count(*) FILTER (
                       WHERE p.market_price_source IN ('book', 'book_stale')
                   ) AS book_quotes,
                   count(*) FILTER (WHERE b.book_id IS NULL) AS books_missing,
                   count(*) FILTER (
                       WHERE b.book_id IS NOT NULL
                         AND (b.best_bid IS NULL OR b.best_ask IS NULL)
                   ) AS books_one_sided,
                   count(*) FILTER (
                       WHERE b.best_bid IS NOT NULL AND b.best_ask IS NOT NULL
                   ) AS books_two_sided
            FROM prediction_runs r
            JOIN bracket_predictions p ON p.run_id = r.run_id
            LEFT JOIN LATERAL (
                SELECT b.book_id, b.best_bid, b.best_ask
                FROM book_snapshots b
                WHERE b.token_id = p.yes_token AND b.observed_at <= r.as_of
                ORDER BY b.observed_at DESC
                LIMIT 1
            ) b ON TRUE
            WHERE r.target_date >= %s AND r.target_date <= %s
            GROUP BY r.target_date
            ORDER BY r.target_date
            """,
            (args.start, args.end),
        ).fetchall()
        market_by_target = {
            target: {
                "market_prices": int(market_prices),
                "book_quotes": int(book_quotes),
                "books_missing": int(books_missing),
                "books_one_sided": int(books_one_sided),
                "books_two_sided": int(books_two_sided),
            }
            for (
                target,
                _predictions,
                market_prices,
                book_quotes,
                books_missing,
                books_one_sided,
                books_two_sided,
            ) in market
        }

    rows = [
        {
            "target_date": target.isoformat(),
            "runs": int(runs),
            "versions": int(versions),
            "predictions": int(predictions),
            "stations": int(stations),
            "pairs": int(pairs),
            "labeled_pairs": int(labels.get(target, 0)),
            **market_by_target.get(
                target,
                {
                    "market_prices": 0,
                    "book_quotes": 0,
                    "books_missing": 0,
                    "books_one_sided": 0,
                    "books_two_sided": 0,
                },
            ),
            "first_as_of": first.isoformat() if first else None,
            "last_as_of": last.isoformat() if last else None,
        }
        for target, runs, versions, predictions, stations, pairs, first, last in targets
    ]
    archive = {
        "forecast_runs": int(forecast[0]),
        "forecast_stations": int(forecast[1]),
        "forecast_models": int(forecast[2]),
        "forecast_first": forecast[3].isoformat() if forecast[3] else None,
        "forecast_last": forecast[4].isoformat() if forecast[4] else None,
        "book_snapshots": int(books[0]),
        "book_first": books[1].isoformat() if books[1] else None,
        "book_last": books[2].isoformat() if books[2] else None,
    }
    payload = {
        "forward_lock": lock_start.isoformat(),
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "targets": rows,
        "archive": archive,
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    print(f"FORWARD LOCK {lock_start.isoformat()} window={args.start}..{args.end}")
    print(
        "target runs versions predictions stations pairs labeled_pairs "
        "market_prices book_quotes books_missing books_one_sided books_two_sided",
    )
    for row in rows:
        print(
            f"{row['target_date']} {row['runs']} {row['versions']} "
            f"{row['predictions']} {row['stations']} {row['pairs']} "
            f"{row['labeled_pairs']} {row['market_prices']} {row['book_quotes']} "
            f"{row['books_missing']} {row['books_one_sided']} "
            f"{row['books_two_sided']}",
        )
    print(
        f"ARCHIVE forecasts={archive['forecast_runs']} "
        f"stations={archive['forecast_stations']} models={archive['forecast_models']} "
        f"first={archive['forecast_first']} last={archive['forecast_last']} "
        f"books={archive['book_snapshots']} "
        f"book_first={archive['book_first']} book_last={archive['book_last']}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
