"""Report quote/book feed gaps, receipt liveness, event age, and unusable rows.

The healthcheck only reports ``now - last_ts``. That hides a feed that was
disconnected for minutes and then resumed. This report measures the gaps
between consecutive unique event timestamps, both globally and per token, and
counts rows that cannot be used for execution.

Quote ticks are update-driven: a quiet token can legitimately have long gaps.
The global series is the feed-liveness signal; per-token rows below
``--min-events`` are omitted. ``--warmup-minutes`` ignores gaps starting in the
first N minutes of observed data, which separates collector startup from real
steady-state outages.

Example:
    .venv/bin/python scripts/data_gap_report.py --hours 2 --warmup-minutes 10
    .venv/bin/python scripts/data_gap_report.py --hours 24 --json
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from datetime import UTC, datetime, timedelta

from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


def _gaps(timestamps: list[datetime], *, warmup_minutes: float = 0.0) -> list[float]:
    ordered = sorted(set(timestamps))
    if not ordered:
        return []
    warmup_end = ordered[0] + timedelta(minutes=warmup_minutes)
    return [
        (right - left).total_seconds()
        for left, right in zip(ordered, ordered[1:], strict=False)
        if left >= warmup_end
    ]


def _summary(gaps: list[float]) -> dict[str, float | int]:
    return {
        "n_gaps": len(gaps),
        "p50_s": _percentile(gaps, 0.50),
        "p95_s": _percentile(gaps, 0.95),
        "p99_s": _percentile(gaps, 0.99),
        "max_s": max(gaps, default=0.0),
        "gt_5s": sum(gap > 5.0 for gap in gaps),
        "gt_120s": sum(gap > 120.0 for gap in gaps),
    }


def _same_timestamp_summary(keys: list[tuple[str, datetime]]) -> dict[str, int]:
    counts = Counter(keys)
    groups = [count for count in counts.values() if count > 1]
    return {
        "same_timestamp_groups": len(groups),
        "same_timestamp_rows": sum(count - 1 for count in groups),
    }


def _age_summary(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {
            "n": 0,
            "p50_s": 0.0,
            "p95_s": 0.0,
            "p99_s": 0.0,
            "max_s": 0.0,
            "negative": 0,
        }
    return {
        "n": len(values),
        "p50_s": _percentile(values, 0.50),
        "p95_s": _percentile(values, 0.95),
        "p99_s": _percentile(values, 0.99),
        "max_s": max(values),
        "negative": sum(value < 0 for value in values),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--hours", type=float, default=24.0)
    parser.add_argument(
        "--start",
        type=datetime.fromisoformat,
        default=None,
        help="window start (ISO-8601, timezone-aware); overrides --hours",
    )
    parser.add_argument(
        "--end",
        type=datetime.fromisoformat,
        default=None,
        help="window end (ISO-8601, timezone-aware; default now)",
    )
    parser.add_argument("--min-events", type=int, default=20)
    parser.add_argument(
        "--warmup-minutes",
        type=float,
        default=0.0,
        help="ignore gaps that start in the first N minutes of observed data",
    )
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.hours <= 0:
        parser.error("--hours must be positive")
    end = args.end or datetime.now(UTC)
    if end.tzinfo is None:
        parser.error("--end must be timezone-aware")
    start = args.start or end - timedelta(hours=args.hours)
    if start.tzinfo is None:
        parser.error("--start must be timezone-aware")
    if start >= end:
        parser.error("--start must be before --end")
    if args.min_events < 2:
        parser.error("--min-events must be at least 2")
    if args.warmup_minutes < 0:
        parser.error("--warmup-minutes must be non-negative")
    if args.top < 0:
        parser.error("--top must be non-negative")

    with PostgresStore(args.dsn) as store:
        quote_rows = store.conn.execute(
            """
            SELECT token_id, observed_at, received_at,
                   bid_price, ask_price, bid_size, ask_size
            FROM quote_ticks
            WHERE observed_at >= %s AND observed_at <= %s
              AND received_at <= %s
            ORDER BY observed_at
            """,
            (start, end, end),
        ).fetchall()
        book_rows = store.conn.execute(
            """
            SELECT token_id, observed_at, created_at, best_bid, best_ask, bids, asks
            FROM book_snapshots
            WHERE observed_at >= %s AND observed_at <= %s
              AND created_at <= %s
            ORDER BY observed_at
            """,
            (start, end, end),
        ).fetchall()

    quote_invalid = 0
    quote_no_depth = 0
    quote_ages: list[float] = []
    quote_by_token: dict[str, list[datetime]] = {}
    quote_times: list[datetime] = []
    quote_receipts: list[datetime] = [row[2] for row in quote_rows if row[2] is not None]
    quote_keys: list[tuple[str, datetime]] = []
    for token_id, observed_at, received_at, bid, ask, bid_size, ask_size in quote_rows:
        if (
            bid is None
            or ask is None
            or bid_size is None
            or ask_size is None
            or bid < 0
            or ask <= 0
            or ask > 1
            or bid > ask
        ):
            quote_invalid += 1
            continue
        if bid_size <= 0 or ask_size <= 0:
            quote_no_depth += 1
        quote_times.append(observed_at)
        quote_by_token.setdefault(token_id, []).append(observed_at)
        quote_keys.append((token_id, observed_at))
        quote_ages.append((received_at - observed_at).total_seconds())

    book_invalid = 0
    book_empty = 0
    book_one_sided = 0
    book_ages: list[float] = []
    book_by_token: dict[str, list[datetime]] = {}
    book_times: list[datetime] = []
    book_receipts: list[datetime] = [row[2] for row in book_rows if row[2] is not None]
    book_keys: list[tuple[str, datetime]] = []
    for token_id, observed_at, created_at, best_bid, best_ask, bids, asks in book_rows:
        if not isinstance(bids, list) or not isinstance(asks, list):
            book_invalid += 1
            continue
        if not bids and not asks:
            book_empty += 1
            continue
        if (
            (bids and best_bid is None)
            or (asks and best_ask is None)
            or (best_bid is not None and not 0 <= best_bid <= 1)
            or (best_ask is not None and not 0 < best_ask <= 1)
            or (best_bid is not None and best_ask is not None and best_bid > best_ask)
        ):
            book_invalid += 1
            continue
        if not bids or not asks:
            book_one_sided += 1
        book_times.append(observed_at)
        book_by_token.setdefault(token_id, []).append(observed_at)
        book_keys.append((token_id, observed_at))
        book_ages.append((created_at - observed_at).total_seconds())

    quote_summary = _summary(_gaps(quote_times, warmup_minutes=args.warmup_minutes))
    book_summary = _summary(_gaps(book_times, warmup_minutes=args.warmup_minutes))
    quote_receipt_gaps = _summary(
        _gaps(quote_receipts, warmup_minutes=args.warmup_minutes),
    )
    book_receipt_gaps = _summary(
        _gaps(book_receipts, warmup_minutes=args.warmup_minutes),
    )
    quote_groups = [
        {
            "token_id": token_id,
            "events": len(times),
            **_summary(_gaps(times, warmup_minutes=args.warmup_minutes)),
        }
        for token_id, times in quote_by_token.items()
        if len(times) >= args.min_events
    ]
    quote_groups.sort(key=lambda item: float(item["p95_s"]), reverse=True)
    quote_age = _age_summary(
        [
            age
            for observed_at, age in zip(quote_times, quote_ages, strict=True)
            if quote_times
            and observed_at >= quote_times[0] + timedelta(minutes=args.warmup_minutes)
        ],
    )
    book_age = _age_summary(
        [
            age
            for observed_at, age in zip(book_times, book_ages, strict=True)
            if book_times and observed_at >= book_times[0] + timedelta(minutes=args.warmup_minutes)
        ],
    )

    report = {
        "window": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "hours": (end - start).total_seconds() / 3600.0,
            "warmup_minutes": args.warmup_minutes,
        },
        "quotes": {
            **quote_summary,
            "rows": len(quote_rows),
            "valid": len(quote_times),
            "invalid": quote_invalid,
            "no_depth": quote_no_depth,
            "tokens": len(quote_by_token),
            "tokens_reported": len(quote_groups),
            "event_age": quote_age,
            "receipt_gap": quote_receipt_gaps,
            "receipt_gap_kind": "wss_stream",
            **_same_timestamp_summary(quote_keys),
            "worst_by_p95": quote_groups[: args.top],
        },
        "books": {
            **book_summary,
            "rows": len(book_rows),
            "valid": len(book_times),
            "invalid": book_invalid,
            "empty": book_empty,
            "one_sided": book_one_sided,
            "event_age": book_age,
            "insert_gap": book_receipt_gaps,
            "insert_gap_kind": "rest_polling_5min",
            **_same_timestamp_summary(book_keys),
            "tokens": len(book_by_token),
        },
    }

    if args.json:
        print(json.dumps(report, indent=2, default=str))
        return 0

    print(
        f"window={start.isoformat()}..{end.isoformat()} "
        f"hours={(end - start).total_seconds() / 3600.0:.2f} "
        f"warmup={args.warmup_minutes:g}m\n"
        f"quotes rows={len(quote_rows)} valid={len(quote_times)} "
        f"invalid={quote_invalid} no_depth={quote_no_depth} "
        f"tokens={len(quote_by_token)} "
        f"gaps={quote_summary['n_gaps']} p50={quote_summary['p50_s']:.3f}s "
        f"p95={quote_summary['p95_s']:.3f}s p99={quote_summary['p99_s']:.3f}s "
        f"max={quote_summary['max_s']:.3f}s "
        f">5s={quote_summary['gt_5s']} >120s={quote_summary['gt_120s']} "
        f"age_p50={quote_age['p50_s']:.3f}s "
        f"p95={quote_age['p95_s']:.3f}s "
        f"p99={quote_age['p99_s']:.3f}s "
        f"max={quote_age['max_s']:.3f}s "
        f"negative={quote_age['negative']} "
        f"same_ts={_same_timestamp_summary(quote_keys)['same_timestamp_rows']} "
        f"receipt_p50={quote_receipt_gaps['p50_s']:.3f}s "
        f"p95={quote_receipt_gaps['p95_s']:.3f}s "
        f"p99={quote_receipt_gaps['p99_s']:.3f}s "
        f"max={quote_receipt_gaps['max_s']:.3f}s "
        f"receipt_>5s={quote_receipt_gaps['gt_5s']} "
        f"receipt_>120s={quote_receipt_gaps['gt_120s']}\n"
        f"books  rows={len(book_rows)} valid={len(book_times)} "
        f"invalid={book_invalid} empty={book_empty} one_sided={book_one_sided} "
        f"tokens={len(book_by_token)} "
        f"gaps={book_summary['n_gaps']} p50={book_summary['p50_s']:.3f}s "
        f"p95={book_summary['p95_s']:.3f}s p99={book_summary['p99_s']:.3f}s "
        f"max={book_summary['max_s']:.3f}s "
        f">5s={book_summary['gt_5s']} >120s={book_summary['gt_120s']} "
        f"age_p50={book_age['p50_s']:.3f}s "
        f"p95={book_age['p95_s']:.3f}s "
        f"p99={book_age['p99_s']:.3f}s "
        f"max={book_age['max_s']:.3f}s "
        f"negative={book_age['negative']} "
        f"same_ts={_same_timestamp_summary(book_keys)['same_timestamp_rows']} "
        f"insert_p50={book_receipt_gaps['p50_s']:.3f}s "
        f"p95={book_receipt_gaps['p95_s']:.3f}s "
        f"p99={book_receipt_gaps['p99_s']:.3f}s "
        f"max={book_receipt_gaps['max_s']:.3f}s "
        f"insert_>5s={book_receipt_gaps['gt_5s']} "
        f"insert_>120s={book_receipt_gaps['gt_120s']} "
        f"(REST polling, not liveness)",
    )
    if quote_groups:
        print(f"\nworst quote tokens by p95 (min_events={args.min_events}):")
        for item in quote_groups[: args.top]:
            print(
                f"  {str(item['token_id'])[:16]} events={item['events']} "
                f"p95={float(item['p95_s']):.3f}s max={float(item['max_s']):.3f}s "
                f">5s={item['gt_5s']}",
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
