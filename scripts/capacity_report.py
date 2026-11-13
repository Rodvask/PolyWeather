#!/usr/bin/env python
"""Report stored L2 ask capacity and per-token book gaps.

Capacity is the visible YES ask depth at or below ``--max-price`` on each
stored book. Book gaps are measured between consecutive stored snapshots of
the same token, so a slow collector cannot look like deep liquidity. This is a
read-only report; it does not place orders or modify the database.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from polyweather.domain.slugs import parse_weather_event_slug
from polyweather.domain.stations import get_station_by_slug_city
from polyweather.ops.capacity import CapacityBook, summarize_capacity
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _parse_asks(raw: Any) -> tuple[tuple[float, float], ...]:
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, list):
        return ()
    levels: list[tuple[float, float]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            price = float(item["price"])
            size = float(item["size"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0.0 < price < 1.0 and size > 0.0:
            levels.append((price, size))
    return tuple(sorted(levels))


def _load_books(
    store: PostgresStore,
    *,
    start: date,
    end: date,
) -> tuple[list[CapacityBook], int]:
    rows = store.conn.execute(
        """
        WITH latest_market AS (
            SELECT DISTINCT ON (market_id)
                   market_id, event_slug, version, token_yes, tick_size
            FROM market_snapshots
            ORDER BY market_id, snapshot_id DESC
        )
        SELECT b.token_id, b.observed_at, m.event_slug, m.version,
               b.best_ask, b.best_bid, b.ask_size, b.asks, m.tick_size
        FROM book_snapshots b
        JOIN latest_market m USING (market_id)
        WHERE b.observed_at >= %s
          AND b.observed_at < %s
          AND b.token_id = m.token_yes
          AND b.best_bid IS NOT NULL
          AND b.best_ask IS NOT NULL
          AND b.best_bid > 0
          AND b.best_ask < 1
          AND b.best_bid < b.best_ask
        ORDER BY b.token_id, b.observed_at
        """,
        (
            datetime.combine(start, time.min, tzinfo=UTC),
            datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC),
        ),
    ).fetchall()
    books: list[CapacityBook] = []
    skipped_unknown = 0
    for (
        token_id,
        observed_at,
        event_slug,
        version,
        best_ask,
        best_bid,
        ask_size,
        raw_asks,
        tick_size,
    ) in rows:
        ref = parse_weather_event_slug(str(event_slug))
        station = (
            get_station_by_slug_city(ref.city_slug) if ref is not None else None
        )
        if ref is None or station is None:
            skipped_unknown += 1
            continue
        books.append(
            CapacityBook(
                token_id=str(token_id),
                observed_at=observed_at,
                station=station.icao,
                kind=ref.kind,
                version=str(version or ref.version),
                best_ask=None if best_ask is None else float(best_ask),
                top_depth=float(ask_size or 0.0),
                asks=_parse_asks(raw_asks),
                best_bid=None if best_bid is None else float(best_bid),
                tick_size=0.01 if tick_size is None else float(tick_size),
            ),
        )
    return books, skipped_unknown


def _write_report(path: Path, report: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(
                json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
            )
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _fmt(value: object, digits: int = 2) -> str:
    return "nan" if value is None else f"{float(value):.{digits}f}"


def _line(summary: dict[str, object]) -> str:
    gaps = summary["rest_book_gaps"]
    thresholds = summary["thresholds"]
    assert isinstance(gaps, dict)
    assert isinstance(thresholds, dict)
    return (
        f"books={summary['books']} tokens={summary['tokens']} "
        f"priced={summary['priced_books']} no_ask={summary['no_ask_books']} "
        f"limit p50={_fmt(summary['limit_p50'], 4)} "
        f"p95={_fmt(summary['limit_p95'], 4)} "
        f"capacity p50={_fmt(summary['capacity_p50'])} "
        f"p90={_fmt(summary['capacity_p90'])} "
        f"p95={_fmt(summary['capacity_p95'])} "
        f"max={_fmt(summary['capacity_max'])} "
        f"min_order_books={summary['min_order_books']} "
        f">=10={thresholds['10']} >=25={thresholds['25']} "
        f">=50={thresholds['50']} >=100={thresholds['100']} "
        f"top_depth p50={_fmt(summary['top_depth_p50'])} "
        f"p95={_fmt(summary['top_depth_p95'])} "
        f"levels_p50={_fmt(summary['levels_p50'], 1)} "
        f"rest_book_gap p50={_fmt(gaps['p50_s'])}s "
        f"p95={_fmt(gaps['p95_s'])}s p99={_fmt(gaps['p99_s'])}s "
        f"max={_fmt(gaps['max_s'])}s >5s={gaps['gt_5s']} "
        f">120s={gaps['gt_120s']}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--start",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=2),
    )
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=1),
    )
    parser.add_argument("--max-price", type=float, default=0.99)
    parser.add_argument("--min-order-size", type=float, default=5.0)
    parser.add_argument("--max-impact-ticks", type=float, default=2.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()
    if args.end < args.start:
        parser.error("--end must be on or after --start")
    if not 0.0 < args.max_price <= 1.0:
        parser.error("--max-price must be in (0, 1]")
    if args.min_order_size <= 0.0:
        parser.error("--min-order-size must be positive")
    if args.max_impact_ticks < 0.0:
        parser.error("--max-impact-ticks must be non-negative")

    with PostgresStore(args.dsn) as store:
        books, skipped_unknown = _load_books(
            store,
            start=args.start,
            end=args.end,
        )
    report = summarize_capacity(
        books,
        max_price=args.max_price,
        min_order_size=args.min_order_size,
        max_impact_ticks=args.max_impact_ticks,
    )
    payload = {
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "skipped_unknown": skipped_unknown,
        **report,
    }
    if args.json_out is not None:
        _write_report(args.json_out, payload)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    print(
        f"capacity {args.start.isoformat()}..{args.end.isoformat()} "
        f"max_price={args.max_price:.3f} min_order={args.min_order_size:g} "
        f"max_impact_ticks={args.max_impact_ticks:g}"
    )
    print(f"overall {_line(report['overall'])}")
    for station, summary in report["by_station"].items():
        print(f"  {station:8} {_line(summary)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
