#!/usr/bin/env python
"""Report executable L2 depth at the forward decision cutoff.

The report is read-only. For each station/statistic ladder selected by the same
eligibility rule as the forward scorer, it loads the latest stored book at the
station-local decision cutoff, walks the ask ladder under the model's
``probability_lcb`` limit, and reports:

* top-of-book spread and visible size at the best ask;
* total visible depth and raw depth at the limit, with its own per-level walk;
* the 100-share simulated fill, including every consumed price level;
* policy capacity: 10%/25% of visible depth capped by depth within 2 ticks of
  mid, plus the 1/2-tick depth bands from mid and from the best ask.

Raw depth at the limit is not deployable size. It does not score labels, place
orders, or write to the database. A stale or missing book is reported as
degraded rather than silently filled. A station cutoff in the future is
reported as ``future_cutoff`` and never uses a current/future-as-of book.

Example:
    .venv/bin/python scripts/forward_microstructure.py --target-date 2026-11-10
    .venv/bin/python scripts/forward_microstructure.py --target-date 2026-11-10 \
        --details --json-out artifacts/forward/microstructure-2026-11-10.json
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any

from polyweather.data.clob import OrderBook
from polyweather.models.economics import PaperFill, paper_fill_asks
from polyweather.models.evaluation import station_decision_cutoff
from polyweather.models.prediction_eval import select_latest_runs
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_LOCK = Path("docs/forward-lock-2026-11-14.json")
CAPACITY_MAX_SHARES = 1_000_000_000_000.0
STATUS_ORDER = (
    "future_cutoff",
    "missing",
    "missing_metadata",
    "no_lcb",
    "no_asks",
    "no_limit",
    "stale",
    "crossed",
    "no_depth",
    "below_min_order",
    "ok",
)
DEGRADED_STATUSES = {
    "future_cutoff",
    "missing",
    "missing_metadata",
    "no_lcb",
    "no_asks",
    "stale",
    "crossed",
}


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _load_lock(path: Path) -> tuple[str, int, int]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError("forward lock must be a JSON object")
    model_version = payload.get("primary_model_version")
    if not isinstance(model_version, str) or not model_version:
        raise ValueError("forward lock has no primary_model_version")
    cutoff_hour = int(payload.get("decision_cutoff_hour", 15))
    grace_minutes = int(payload.get("cutoff_grace_minutes", 15))
    if not 0 <= cutoff_hour <= 23:
        raise ValueError("forward lock decision_cutoff_hour must be in 0..23")
    if grace_minutes < 0:
        raise ValueError("forward lock cutoff_grace_minutes must be non-negative")
    return model_version, cutoff_hour, grace_minutes


def _decision_limit(
    probability_lcb: Decimal,
    tick_size: Decimal | None,
) -> Decimal | None:
    """Return the plan limit floor-ticked from ``probability_lcb``.

    ``None`` means the venue tick is unavailable; callers must not guess it.
    """
    if probability_lcb <= 0:
        return Decimal(0)
    limit = min(Decimal("0.999"), probability_lcb)
    if tick_size is None or tick_size <= 0:
        return None
    return (limit / tick_size).to_integral_value(rounding=ROUND_FLOOR) * tick_size


def _asks(book: OrderBook) -> list[tuple[float, float]]:
    return [
        (float(level.price), float(level.size))
        for level in book.asks
        if level.price > 0 and level.size > 0
    ]


def _depth_upto(asks: list[tuple[float, float]], max_price: float) -> float:
    return sum(size for price, size in asks if price <= max_price + 1e-12)


def _fill_json(fill: PaperFill | None) -> dict[str, Any] | None:
    if fill is None:
        return None
    return {
        "shares": fill.shares,
        "notional": fill.notional,
        "fee": fill.fee,
        "average_price": fill.average_price,
        "levels": fill.levels,
        "fills": [
            {
                "price": level.price,
                "shares": level.shares,
                "notional": level.notional,
                "fee": level.fee,
            }
            for level in fill.fills
        ],
    }


def _measure_book(
    *,
    prediction: dict[str, Any],
    cutoff: datetime,
    book_row: tuple[datetime, OrderBook] | None,
    max_book_age_seconds: float,
    max_shares: float,
    fee_rate: float,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Measure one bracket at ``cutoff`` without mutating the input."""
    row: dict[str, Any] = {
        **prediction,
        "as_of": prediction["as_of"].isoformat(),
        "target_date": prediction["target_date"].isoformat(),
        "probability_lcb": (
            None
            if prediction["probability_lcb"] is None
            else float(prediction["probability_lcb"])
        ),
        "cutoff": cutoff.isoformat(),
        "status": "missing",
        "book_observed_at": None,
        "book_age_s": None,
        "tick_size": None,
        "min_order_size": None,
        "limit": None,
        "best_bid": None,
        "best_ask": None,
        "visible_depth_at_best": None,
        "mid": None,
        "spread": None,
        "visible_depth_total": 0.0,
        "ask_levels": 0,
        "capacity_at_limit": 0.0,
        "capacity_at_limit_notional": 0.0,
        "capacity_at_limit_levels": None,
        "capacity_10pct": 0.0,
        "capacity_25pct": 0.0,
        "capacity_orderable": False,
        "capacity_at_limit_orderable": False,
        "depth_within_1_tick_from_mid": 0.0,
        "depth_within_2_ticks_from_mid": 0.0,
        "depth_within_1_tick_from_best_ask": 0.0,
        "depth_within_2_ticks_from_best_ask": 0.0,
        "fill": None,
        "fill_shares": None,
    }
    if now is not None and cutoff > now:
        row["status"] = "future_cutoff"
        return row
    if book_row is None:
        return row

    observed_at, book = book_row
    age_seconds = (cutoff - observed_at).total_seconds()
    stale = age_seconds > max_book_age_seconds
    row["status"] = "stale" if stale else "ok"
    row["book_observed_at"] = observed_at.isoformat()
    row["book_age_s"] = age_seconds
    row["tick_size"] = None if book.tick_size is None else float(book.tick_size)
    row["min_order_size"] = (
        None if book.min_order_size is None else float(book.min_order_size)
    )
    asks = _asks(book)
    row["ask_levels"] = len(asks)
    row["visible_depth_total"] = sum(size for _, size in asks)
    if book.best_ask is not None:
        row["best_ask"] = float(book.best_ask.price)
        row["visible_depth_at_best"] = float(book.best_ask.size)
    if book.best_bid is not None:
        row["best_bid"] = float(book.best_bid.price)
    if book.mid is not None:
        row["mid"] = float(book.mid)
    if book.spread is not None:
        row["spread"] = float(book.spread)

    if book.tick_size is None or book.min_order_size is None:
        row["status"] = "stale" if stale else "missing_metadata"
        return row
    if not asks:
        row["status"] = "stale" if stale else "no_asks"
        return row
    if (
        row["status"] == "ok"
        and book.best_bid is not None
        and book.best_ask is not None
        and float(book.best_bid.price) >= float(book.best_ask.price)
    ):
        row["status"] = "crossed"

    lcb = prediction.get("probability_lcb")
    if lcb is None:
        row["status"] = "stale" if stale else "no_lcb"
        return row
    limit = _decision_limit(Decimal(str(lcb)), book.tick_size)
    if limit is None:
        row["status"] = "stale" if stale else "missing_metadata"
        return row
    row["limit"] = float(limit)
    if limit <= 0:
        row["status"] = "stale" if stale else "no_limit"
        return row

    capacity = paper_fill_asks(
        asks,
        max_shares=CAPACITY_MAX_SHARES,
        max_price=float(limit),
        fee_rate=fee_rate,
        min_order_size=0.0,
    )
    if capacity is None:
        row["status"] = "no_depth" if row["status"] == "ok" else row["status"]
        return row

    tick = float(book.tick_size)
    best_ask = float(book.best_ask.price)
    mid = float(book.mid) if book.mid is not None else best_ask
    limit_float = float(limit)
    band_1_mid = min(limit_float, mid + tick)
    band_2_mid = min(limit_float, mid + 2 * tick)
    band_1_ask = min(limit_float, best_ask + tick)
    band_2_ask = min(limit_float, best_ask + 2 * tick)
    visible_total = float(row["visible_depth_total"])
    depth_1_mid = _depth_upto(asks, band_1_mid)
    depth_2_mid = _depth_upto(asks, band_2_mid)
    depth_1_ask = _depth_upto(asks, band_1_ask)
    depth_2_ask = _depth_upto(asks, band_2_ask)
    capacity_at_limit = float(capacity.shares)
    capacity_10pct = min(0.10 * visible_total, capacity_at_limit, depth_2_mid)
    capacity_25pct = min(0.25 * visible_total, capacity_at_limit, depth_2_mid)
    min_order = float(book.min_order_size)

    row["capacity_at_limit_levels"] = _fill_json(capacity)
    row["capacity_at_limit"] = capacity_at_limit
    row["capacity_at_limit_notional"] = float(capacity.notional)
    row["capacity_10pct"] = capacity_10pct
    row["capacity_25pct"] = capacity_25pct
    row["capacity_at_limit_orderable"] = capacity_at_limit >= min_order
    row["capacity_orderable"] = capacity_10pct >= min_order
    row["depth_within_1_tick_from_mid"] = depth_1_mid
    row["depth_within_2_ticks_from_mid"] = depth_2_mid
    row["depth_within_1_tick_from_best_ask"] = depth_1_ask
    row["depth_within_2_ticks_from_best_ask"] = depth_2_ask

    fill = paper_fill_asks(
        asks,
        max_shares=max_shares,
        max_price=float(limit),
        fee_rate=fee_rate,
        min_order_size=float(book.min_order_size),
    )
    row["fill"] = _fill_json(fill)
    row["fill_shares"] = None if fill is None else fill.shares
    if row["status"] == "ok" and fill is None:
        row["status"] = "below_min_order"
    return row


def _fetch_rows(
    store: PostgresStore,
    *,
    target_date: date,
    run_id: int | None,
    model_version: str | None,
    statistics: set[str],
) -> list[tuple[Any, ...]]:
    clauses = ["r.target_date = %s", "p.statistic = ANY(%s)"]
    params: list[object] = [target_date, sorted(statistics)]
    if run_id is not None:
        clauses.append("r.run_id = %s")
        params.append(run_id)
    if model_version is not None:
        clauses.append("r.model_version = %s")
        params.append(model_version)
    return list(
        store.conn.execute(
            f"""
            SELECT r.run_id, r.as_of, r.target_date, r.model, r.model_version,
                   r.lead_days, p.prediction_id, p.station_id, p.statistic,
                   p.event_id, p.market_id, p.yes_token, p.bracket_label,
                   p.probability, p.probability_lcb
            FROM prediction_runs r
            JOIN bracket_predictions p ON p.run_id = r.run_id
            WHERE {' AND '.join(clauses)}
            ORDER BY r.run_id, p.station_id, p.statistic, p.bracket_label
            """,
            params,
        ).fetchall()
    )


def _select_rows(
    rows: list[tuple[Any, ...]],
    *,
    target_date: date,
    cutoff_hour: int,
    grace_minutes: int,
    all_runs: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    eligible: list[dict[str, Any]] = []
    late: set[int] = set()
    for row in rows:
        (
            run_id,
            as_of,
            row_target,
            model,
            model_version,
            lead_days,
            prediction_id,
            station_id,
            statistic,
            event_id,
            market_id,
            yes_token,
            bracket_label,
            probability,
            probability_lcb,
        ) = row
        if row_target != target_date:
            continue
        cutoff = station_decision_cutoff(
            target_date,
            str(station_id),
            cutoff_hour=cutoff_hour,
            grace_minutes=grace_minutes,
        )
        if as_of > cutoff:
            late.add(int(run_id))
            continue
        eligible.append(
            {
                "run_id": int(run_id),
                "as_of": as_of,
                "model": model,
                "model_version": model_version,
                "lead_days": int(lead_days),
                "prediction_id": int(prediction_id),
                "station_id": str(station_id),
                "statistic": str(statistic),
                "event_id": None if event_id is None else str(event_id),
                "market_id": str(market_id),
                "yes_token": None if yes_token is None else str(yes_token),
                "bracket_label": str(bracket_label),
                "probability": float(probability),
                "probability_lcb": (
                    None if probability_lcb is None else Decimal(str(probability_lcb))
                ),
                "target_date": target_date,
            },
        )

    skipped_snapshot_runs = 0
    if not all_runs and len({row["run_id"] for row in eligible}) > 1:
        selected = select_latest_runs(
            (
                row["run_id"],
                row["as_of"],
                str(row["model_version"]),
                target_date,
                row["lead_days"],
                row["station_id"],
            )
            for row in eligible
        )
        all_run_ids = {row["run_id"] for row in eligible}
        eligible = [
            row
            for row in eligible
            if selected.get(
                (
                    str(row["model_version"]),
                    target_date,
                    row["lead_days"],
                    row["station_id"],
                ),
            )
            == row["run_id"]
        ]
        skipped_snapshot_runs = len(all_run_ids - {row["run_id"] for row in eligible})
    return eligible, [{"run_id": run_id} for run_id in sorted(late)], skipped_snapshot_runs


def _summarize_groups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        event_key = str(
            row["event_id"]
            or f"{row['station_id']}:{row['statistic']}:{row['target_date']}",
        )
        groups[(row["station_id"], row["statistic"], event_key)].append(row)

    summaries: list[dict[str, Any]] = []
    for (station_id, statistic, event_key), group in sorted(groups.items()):
        counts = {
            status: sum(1 for row in group if row["status"] == status)
            for status in STATUS_ORDER
        }
        book_rows = [row for row in group if row["book_observed_at"] is not None]
        usable_rows = [row for row in group if row["status"] == "ok"]
        max_capacity_row = max(
            usable_rows,
            key=lambda row: row["capacity_10pct"],
            default=None,
        )
        if max_capacity_row is not None and max_capacity_row["capacity_10pct"] <= 0:
            max_capacity_row = None
        max_limit_row = max(
            usable_rows,
            key=lambda row: row["capacity_at_limit"],
            default=None,
        )
        if max_limit_row is not None and max_limit_row["capacity_at_limit"] <= 0:
            max_limit_row = None
        fill_rows = [row for row in usable_rows if row["fill_shares"] is not None]
        summaries.append(
            {
                "station_id": station_id,
                "statistic": statistic,
                "event_id": event_key,
                "brackets": len(group),
                "books": len(book_rows),
                "counts": {status: count for status, count in counts.items() if count},
                "visible_depth_total": sum(
                    row["visible_depth_total"] for row in usable_rows
                ),
                "capacity_at_limit": sum(
                    row["capacity_at_limit"] for row in usable_rows
                ),
                "capacity_at_limit_notional": sum(
                    row["capacity_at_limit_notional"] for row in usable_rows
                ),
                "capacity_10pct": sum(row["capacity_10pct"] for row in usable_rows),
                "capacity_25pct": sum(row["capacity_25pct"] for row in usable_rows),
                "capacity_brackets": sum(
                    1 for row in usable_rows if row["capacity_10pct"] > 0
                ),
                "fills": len(fill_rows),
                "fill_shares": sum(row["fill_shares"] or 0.0 for row in fill_rows),
                "max_capacity_10pct": (
                    0.0
                    if max_capacity_row is None
                    else max_capacity_row["capacity_10pct"]
                ),
                "max_capacity_10pct_bracket": (
                    None
                    if max_capacity_row is None
                    else max_capacity_row["bracket_label"]
                ),
                "max_capacity_10pct_limit": (
                    None if max_capacity_row is None else max_capacity_row["limit"]
                ),
                "max_capacity_at_limit": (
                    0.0 if max_limit_row is None else max_limit_row["capacity_at_limit"]
                ),
                "max_capacity_at_limit_bracket": (
                    None if max_limit_row is None else max_limit_row["bracket_label"]
                ),
                "max_visible_depth_at_best": max(
                    (row["visible_depth_at_best"] or 0.0 for row in book_rows),
                    default=0.0,
                ),
                "status": (
                    "degraded"
                    if any(row["status"] in DEGRADED_STATUSES for row in group)
                    else "ok"
                ),
            },
        )
    return summaries


def _print_row(row: dict[str, Any]) -> None:
    fill = row["fill"]
    fill_text = (
        "none"
        if fill is None
        else f"{fill['shares']:.2f}@{fill['average_price']:.4f}"
    )
    print(
        f"{row['station_id']} {row['statistic']:<7} {row['bracket_label']:>17} "
        f"limit={row['limit']} ask={row['best_ask']} "
        f"ask_sz={row['visible_depth_at_best']} spread={row['spread']} "
        f"fill={fill_text} levels={0 if fill is None else fill['levels']} "
        f"depth_limit={row['capacity_at_limit']:.2f} "
        f"cap10={row['capacity_10pct']:.2f} cap25={row['capacity_25pct']:.2f} "
        f"age={row['book_age_s']} status={row['status']}",
    )


def _print_summary(summary: dict[str, Any]) -> None:
    counts = ",".join(f"{key}={value}" for key, value in summary["counts"].items())
    print(
        f"{summary['station_id']} {summary['statistic']:<7} "
        f"brackets={summary['brackets']} books={summary['books']} "
        f"depth_limit={summary['capacity_at_limit']:.2f} "
        f"cap10={summary['capacity_10pct']:.2f} "
        f"cap25={summary['capacity_25pct']:.2f} "
        f"max_cap10={summary['max_capacity_10pct']:.2f}@"
        f"{summary['max_capacity_10pct_bracket']} "
        f"fills={summary['fills']} fill_shares={summary['fill_shares']:.2f} "
        f"status={summary['status']} "
        f"counts={counts or 'none'}",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--target-date", type=_date, required=True)
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument(
        "--model-version",
        default=None,
        help="default: primary model version in the active forward lock",
    )
    parser.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--max-book-age-seconds", type=float, default=300.0)
    parser.add_argument("--max-shares", type=float, default=100.0)
    parser.add_argument("--fee-rate", type=float, default=0.05)
    parser.add_argument(
        "--statistics",
        default="highest",
        help="comma-separated highest/lowest to report (default: highest)",
    )
    parser.add_argument("--all-runs", action="store_true")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    if args.max_book_age_seconds <= 0:
        parser.error("--max-book-age-seconds must be positive")
    if args.max_shares <= 0:
        parser.error("--max-shares must be positive")
    if args.fee_rate < 0:
        parser.error("--fee-rate must be non-negative")
    statistics = {value.strip() for value in args.statistics.split(",") if value.strip()}
    invalid_statistics = statistics - {"highest", "lowest"}
    if invalid_statistics:
        parser.error(f"invalid statistics: {sorted(invalid_statistics)}")
    if not statistics:
        parser.error("--statistics cannot be empty")

    model_version = args.model_version
    cutoff_hour = 15
    grace_minutes = 15
    if model_version is None and args.run_id is None:
        try:
            model_version, cutoff_hour, grace_minutes = _load_lock(args.lock)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            parser.error(str(exc))
    elif args.lock.exists():
        try:
            _, cutoff_hour, grace_minutes = _load_lock(args.lock)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            parser.error(str(exc))

    with PostgresStore(args.dsn) as store:
        rows = _fetch_rows(
            store,
            target_date=args.target_date,
            run_id=args.run_id,
            model_version=model_version,
            statistics=statistics,
        )
        selected, late, skipped_snapshot_runs = _select_rows(
            rows,
            target_date=args.target_date,
            cutoff_hour=cutoff_hour,
            grace_minutes=grace_minutes,
            all_runs=args.all_runs,
        )
        now = datetime.now(UTC)
        measured: list[dict[str, Any]] = []
        for prediction in selected:
            token_id = prediction["yes_token"]
            cutoff = station_decision_cutoff(
                args.target_date,
                prediction["station_id"],
                cutoff_hour=cutoff_hour,
                grace_minutes=grace_minutes,
            )
            book_row = (
                None
                if token_id is None
                else store.latest_book(token_id, as_of=cutoff)
            )
            measured.append(
                _measure_book(
                    prediction=prediction,
                    cutoff=cutoff,
                    book_row=book_row,
                    max_book_age_seconds=args.max_book_age_seconds,
                    max_shares=args.max_shares,
                    fee_rate=args.fee_rate,
                    now=now,
                ),
            )

    summaries = _summarize_groups(measured)
    overall_status = (
        "empty"
        if not measured
        else "degraded"
        if any(row["status"] in DEGRADED_STATUSES for row in measured)
        else "ok"
    )
    runs: dict[int, dict[str, Any]] = {}
    for row in measured:
        run = runs.setdefault(
            row["run_id"],
            {
                "run_id": row["run_id"],
                "as_of": row["as_of"],
                "model": row["model"],
                "model_version": row["model_version"],
                "station_ids": set(),
            },
        )
        run["station_ids"].add(row["station_id"])
    run_rows = [
        {**run, "station_ids": sorted(run["station_ids"])}
        for run in sorted(runs.values(), key=lambda item: item["run_id"])
    ]
    payload = {
        "target_date": args.target_date.isoformat(),
        "model_version": model_version,
        "parameters": {
            "cutoff_hour": cutoff_hour,
            "grace_minutes": grace_minutes,
            "max_book_age_seconds": args.max_book_age_seconds,
            "max_shares": args.max_shares,
            "fee_rate": args.fee_rate,
            "statistics": sorted(statistics),
            "all_runs": args.all_runs,
        },
        "status": overall_status,
        "runs": run_rows,
        "skipped_late_runs": late,
        "skipped_snapshot_runs": skipped_snapshot_runs,
        "summary": summaries,
        "brackets": measured,
    }

    if args.details:
        print(
            f"target={args.target_date} model={model_version or 'any'} "
            f"cutoff={cutoff_hour}:00+{grace_minutes}m "
            f"max_book_age={args.max_book_age_seconds:.0f}s "
            f"max_shares={args.max_shares:.2f} fee_rate={args.fee_rate}",
        )
        for row in measured:
            _print_row(row)
    for summary in summaries:
        _print_summary(summary)
    usable = [row for row in measured if row["status"] == "ok"]
    print(
        f"MICROSTRUCTURE target={args.target_date} status={overall_status} "
        f"runs={len(runs)} brackets={len(measured)} "
        f"books={sum(1 for row in measured if row['book_observed_at'] is not None)} "
        f"depth_limit={sum(row['capacity_at_limit'] for row in usable):.2f} "
        f"cap10={sum(row['capacity_10pct'] for row in usable):.2f} "
        f"cap25={sum(row['capacity_25pct'] for row in usable):.2f} "
        f"max_cap10={max((row['capacity_10pct'] for row in usable), default=0.0):.2f} "
        f"fills={sum(1 for row in usable if row['fill_shares'] is not None)} "
        f"late={len(late)} skipped_snapshots={skipped_snapshot_runs}",
    )
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(payload, indent=2, sort_keys=True, allow_nan=False),
        )
        print(f"wrote {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
