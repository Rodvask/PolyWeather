#!/usr/bin/env python
"""Risk-approve order intents for a persisted prediction run.

This is a dry-run preflight. It never signs or submits an order and never writes
to Postgres. By default it reads the point-in-time L2 book used by shadow;
``--live-books`` fetches the current public CLOB book instead. Approved intents
are the exact objects a future execution adapter would receive. Sizing defaults
to fractional Kelly (``--sizing fixed`` keeps the legacy fixed cap).
``--shadow-state`` seeds exposure and realized P&L from paper shadows at a
point-in-time cutoff (run ``as_of`` for stored books, now for live books).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from collections import Counter
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any

from polyweather.data.clob import ClobClient, OrderBook
from polyweather.execution import (
    OrderPlan,
    OrderPolicy,
    PaperPortfolio,
    PreflightItem,
    RiskLimits,
    SizingPolicy,
    build_paper_portfolio,
    plan_buy_order,
    preflight_plans,
    size_order,
)
from polyweather.models.drift import DriftMultiplierIndex
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


async def _fetch_live_books(
    tokens: list[str],
) -> tuple[dict[str, tuple[datetime, OrderBook]], dict[str, str]]:
    books: dict[str, tuple[datetime, OrderBook]] = {}
    errors: dict[str, str] = {}
    async with ClobClient() as client:
        for token in tokens:
            try:
                book = await client.get_book(token)
                books[token] = (_live_book_time(book.timestamp), book)
            except Exception as exc:  # noqa: BLE001 - reported per token, not fatal
                errors[token] = f"{type(exc).__name__}: {exc}"
    return books, errors


def _live_book_time(raw: str | None) -> datetime:
    """Use the exchange timestamp when present; fall back to receipt time."""
    if raw:
        try:
            value = float(raw)
            if value > 1e14:  # microseconds
                value /= 1_000_000
            elif value > 1e11:  # milliseconds
                value /= 1_000
            return datetime.fromtimestamp(value, UTC)
        except (OverflowError, OSError, ValueError):
            pass
    return datetime.now(UTC)


def _load_drift_index(
    path: Path,
) -> tuple[DriftMultiplierIndex, str, date, date]:
    raw = path.read_bytes()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("drift report must be a JSON object")
    if payload.get("complete") is not True:
        raise ValueError(
            "drift report is filtered/incomplete; regenerate without "
            "--only-degraded, --station, --model or --lead",
        )
    scopes = payload.get("scopes")
    if not isinstance(scopes, list):
        raise ValueError("drift report must contain a scopes list")
    try:
        start = date.fromisoformat(str(payload["start"]))
        end = date.fromisoformat(str(payload["end"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("drift report needs valid start/end dates") from exc
    if start > end:
        raise ValueError("drift report start is after end")
    return DriftMultiplierIndex(scopes), hashlib.sha256(raw).hexdigest(), start, end


def _validate_drift_age(
    *,
    report_end: date,
    as_of: date,
    max_age_days: int,
) -> None:
    if report_end >= as_of:
        raise ValueError(
            f"drift report end {report_end} is not before run as_of {as_of}",
        )
    age_days = (as_of - report_end).days
    if age_days > max_age_days:
        raise ValueError(
            f"drift report is stale: end={report_end} age={age_days}d "
            f"max={max_age_days}d",
        )


def _sizing_for_drift(
    policy: OrderPolicy,
    sizing_policy: SizingPolicy | None,
    multiplier: float,
) -> tuple[OrderPolicy, SizingPolicy | None]:
    """Compose drift with sizing without double-capping Kelly probes."""
    if multiplier >= 1.0:
        return policy, sizing_policy
    if sizing_policy is None:
        return replace(policy, max_shares=policy.max_shares * multiplier), None
    return policy, replace(
        sizing_policy,
        multiplier=sizing_policy.multiplier * multiplier,
    )


def _intent_report(
    item: PreflightItem,
    drift: tuple[float, str] | None = None,
) -> dict[str, Any]:
    plan = item.plan
    decision = item.decision
    report: dict[str, Any] = {
        "prediction_id": plan.prediction_id,
        "event_id": plan.event_id,
        "target_date": plan.target_date.isoformat(),
        "station_id": plan.station_id,
        "statistic": plan.statistic,
        "market_id": plan.market_id,
        "token_id": plan.token_id,
        "bracket": plan.bracket_label,
        "probability_lcb": plan.probability_lcb,
        "expected_edge": plan.expected_edge,
        "risk": {
            "allowed": decision.allowed,
            "approved_quantity": decision.approved_quantity,
            "approved_notional": decision.approved_notional,
            "event_key": decision.event_key,
            "station_key": decision.station_key,
            "reason": decision.reason,
        },
    }
    if drift is not None:
        report["drift"] = {"multiplier": drift[0], "reason": drift[1]}
    if item.intent is not None:
        report["intent"] = {
            "client_order_id": item.intent.client_order_id,
            "market_id": item.intent.market_id,
            "token_id": item.intent.token_id,
            "side": item.intent.side,
            "order_type": item.intent.order_type,
            "time_in_force": item.intent.time_in_force,
            "limit_price": item.intent.limit_price,
            "quantity": item.intent.quantity,
            "created_at": item.intent.created_at.isoformat(),
            "post_only": item.intent.post_only,
        }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument("--max-book-age-seconds", type=float, default=300.0)
    parser.add_argument(
        "--live-books",
        action="store_true",
        help="fetch current public CLOB books instead of stored point-in-time books",
    )
    parser.add_argument("--bankroll", type=float, default=1000.0)
    parser.add_argument("--bracket-fraction", type=float, default=0.01)
    parser.add_argument("--event-fraction", type=float, default=0.03)
    parser.add_argument("--station-fraction", type=float, default=0.05)
    parser.add_argument("--total-fraction", type=float, default=0.30)
    parser.add_argument("--max-open-events", type=int, default=10)
    parser.add_argument("--max-shares", type=float, default=100.0)
    parser.add_argument("--sizing", choices=("fixed", "kelly"), default="kelly")
    parser.add_argument("--kelly-fraction", type=float, default=0.25)
    parser.add_argument("--size-multiplier", type=float, default=1.0)
    drift_source = parser.add_mutually_exclusive_group()
    drift_source.add_argument(
        "--drift-json",
        type=Path,
        default=None,
        help="drift report JSON; scope-local multiplier, fail closed on missing scopes",
    )
    drift_source.add_argument(
        "--drift-latest",
        action="store_true",
        help="load the latest complete PIT-safe drift snapshot from Postgres",
    )
    parser.add_argument(
        "--max-drift-age-days",
        type=int,
        default=3,
        help="maximum age of the drift report end versus run as_of (default: 3)",
    )
    parser.add_argument(
        "--shadow-state",
        action="store_true",
        help="seed exposures and realized P&L from open/settled shadow BUYs",
    )
    parser.add_argument("--daily-loss-fraction", type=float, default=0.02)
    parser.add_argument("--max-drawdown-fraction", type=float, default=0.10)
    parser.add_argument("--min-order-size", type=float, default=5.0)
    parser.add_argument("--min-edge", type=float, default=0.05)
    parser.add_argument("--fee-rate", type=float, default=0.05)
    parser.add_argument("--statistics", default="highest")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    if args.max_book_age_seconds <= 0:
        parser.error("--max-book-age-seconds must be positive")
    if args.bankroll <= 0:
        parser.error("--bankroll must be positive")
    for name in ("bracket_fraction", "event_fraction", "station_fraction", "total_fraction"):
        value = getattr(args, name)
        if not 0.0 < value <= 1.0:
            parser.error(f"--{name.replace('_', '-')} must be in (0, 1]")
    if args.max_open_events < 0:
        parser.error("--max-open-events must be non-negative")
    if args.max_shares <= 0:
        parser.error("--max-shares must be positive")
    if not 0.0 < args.kelly_fraction <= 1.0:
        parser.error("--kelly-fraction must be in (0, 1]")
    if not 0.0 <= args.size_multiplier <= 1.0:
        parser.error("--size-multiplier must be in [0, 1]")
    if args.max_drift_age_days < 0:
        parser.error("--max-drift-age-days must be non-negative")
    drift_index: DriftMultiplierIndex | None = None
    drift_report_hash: str | None = None
    drift_report_start: date | None = None
    drift_report_end: date | None = None
    if args.drift_json is not None:
        try:
            (
                drift_index,
                drift_report_hash,
                drift_report_start,
                drift_report_end,
            ) = _load_drift_index(args.drift_json)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            parser.error(f"--drift-json: {exc}")
    for name in ("daily_loss_fraction", "max_drawdown_fraction"):
        value = getattr(args, name)
        if not 0.0 < value <= 1.0:
            parser.error(f"--{name.replace('_', '-')} must be in (0, 1]")
    if args.min_order_size <= 0:
        parser.error("--min-order-size must be positive")
    if args.min_edge < 0:
        parser.error("--min-edge must be non-negative")
    if args.fee_rate < 0:
        parser.error("--fee-rate must be non-negative")
    statistics = {value.strip() for value in args.statistics.split(",") if value.strip()}
    invalid_statistics = statistics - {"highest", "lowest"}
    if invalid_statistics:
        parser.error(f"invalid statistics: {sorted(invalid_statistics)}")
    if not statistics:
        parser.error("--statistics cannot be empty")

    limits = RiskLimits(
        max_order_notional=args.bankroll * args.bracket_fraction,
        max_event_notional=args.bankroll * args.event_fraction,
        max_station_notional=args.bankroll * args.station_fraction,
        max_total_notional=args.bankroll * args.total_fraction,
        max_open_events=args.max_open_events,
        min_edge=args.min_edge,
        min_order_size=args.min_order_size,
        max_daily_loss=args.bankroll * args.daily_loss_fraction,
        max_drawdown_fraction=args.max_drawdown_fraction,
    )
    policy = OrderPolicy(
        max_shares=args.max_shares,
        min_order_size=args.min_order_size,
        min_edge=args.min_edge,
        fee_rate=args.fee_rate,
    )
    sizing_policy = (
        SizingPolicy(
            bankroll=args.bankroll,
            fraction=args.kelly_fraction,
            multiplier=args.size_multiplier,
            max_shares=args.max_shares,
        )
        if args.sizing == "kelly"
        else None
    )
    paper: PaperPortfolio | None = None
    with PostgresStore(args.dsn) as store:
        if args.run_id is None:
            row = store.conn.execute("SELECT max(run_id) FROM prediction_runs").fetchone()
            run_id = row[0] if row else None
        else:
            run_id = args.run_id
        if run_id is None:
            print("no prediction runs")
            return 0
        run = store.conn.execute(
            """
            SELECT as_of, target_date, model, model_version, lead_days
            FROM prediction_runs
            WHERE run_id = %s
            """,
            (run_id,),
        ).fetchone()
        if run is None:
            print(f"run_id={run_id} not found")
            return 1
        as_of, target_date, model, model_version, lead_days = run
        if args.drift_latest:
            latest = store.latest_complete_drift_report(
                as_of=as_of.date(),
                max_age_days=args.max_drift_age_days,
            )
            if latest is None:
                print(
                    "no complete drift report within PIT/freshness bounds "
                    f"for as_of={as_of.date()} max_age_days={args.max_drift_age_days}",
                )
                return 2
            drift_payload, drift_report_hash = latest
            try:
                drift_report_start = date.fromisoformat(str(drift_payload["start"]))
                drift_report_end = date.fromisoformat(str(drift_payload["end"]))
                drift_index = DriftMultiplierIndex(drift_payload["scopes"])
            except (KeyError, TypeError, ValueError) as exc:
                print(f"drift-latest rejected: {exc}")
                return 2
        if drift_report_end is not None:
            try:
                _validate_drift_age(
                    report_end=drift_report_end,
                    as_of=as_of.date(),
                    max_age_days=args.max_drift_age_days,
                )
            except ValueError as exc:
                print(f"drift report rejected: {exc}")
                return 2

        config: dict[str, object] = {
            "logic_version": 5,
            "surface": "preflight",
            "max_book_age_seconds": args.max_book_age_seconds,
            "live_books": args.live_books,
            "max_shares": args.max_shares,
            "sizing": args.sizing,
            "kelly_fraction": args.kelly_fraction,
            "size_multiplier": args.size_multiplier,
            "drift_source": (
                "json"
                if args.drift_json is not None
                else "latest"
                if args.drift_latest
                else "none"
            ),
            "drift_json": None if args.drift_json is None else str(args.drift_json),
            "drift_report_hash": drift_report_hash,
            "drift_report_start": None
            if drift_report_start is None
            else drift_report_start.isoformat(),
            "drift_report_end": None
            if drift_report_end is None
            else drift_report_end.isoformat(),
            "max_drift_age_days": args.max_drift_age_days,
            "shadow_state": args.shadow_state,
            "daily_loss_fraction": args.daily_loss_fraction,
            "max_drawdown_fraction": args.max_drawdown_fraction,
            "min_order_size": args.min_order_size,
            "share_decimals": 2,
            "min_edge": args.min_edge,
            "fee_rate": args.fee_rate,
            "max_depth_fraction": policy.max_depth_fraction,
            "max_impact_ticks": policy.max_impact_ticks,
            "statistics": sorted(statistics),
            "risk_limits": asdict(limits),
        }
        config_hash = payload_hash(config)
        rows = store.conn.execute(
            """
            SELECT prediction_id, station_id, statistic, market_id, yes_token,
                   bracket_label, probability, probability_lcb, event_id
            FROM bracket_predictions
            WHERE run_id = %s AND statistic = ANY(%s)
            ORDER BY station_id, statistic, bracket_label
            """,
            (run_id, sorted(statistics)),
        ).fetchall()

        tokens = sorted({str(row[4]) for row in rows if row[4]})
        live_books: dict[str, tuple[datetime, OrderBook]] = {}
        live_errors: dict[str, str] = {}
        if args.live_books:
            live_books, live_errors = asyncio.run(_fetch_live_books(tokens))

        plans: list[OrderPlan] = []
        no_book = 0
        stale_book = 0
        missing_metadata = 0
        no_fill = 0
        no_size = 0
        drift_paused = 0
        drift_reduced = 0
        drift_paused_by_reason: Counter[str] = Counter()
        drift_applied: dict[int, tuple[float, str]] = {}
        for (
            prediction_id,
            station_id,
            statistic,
            market_id,
            token_id,
            bracket,
            _probability,
            lcb,
            event_id,
        ) in rows:
            drift_multiplier = 1.0
            drift_reason: str | None = None
            if drift_index is not None:
                drift_multiplier, drift_reason = drift_index.multiplier(
                    station_id=str(station_id),
                    model=str(model),
                    statistic=str(statistic),
                    lead_days=int(lead_days),
                )
                if drift_multiplier <= 0.0:
                    drift_paused += 1
                    drift_paused_by_reason[drift_reason or "unknown"] += 1
                    continue
                if drift_multiplier < 1.0:
                    drift_reduced += 1
                drift_applied[int(prediction_id)] = (drift_multiplier, drift_reason)
            if not token_id:
                no_book += 1
                continue
            if args.live_books:
                live = live_books.get(str(token_id))
                if live is None:
                    no_book += 1
                    continue
                observed_at, book = live
                reference_time = datetime.now(UTC)
            else:
                book_row = store.latest_book(str(token_id), as_of=as_of)
                if book_row is None:
                    no_book += 1
                    continue
                observed_at, book = book_row
                reference_time = as_of
            age_seconds = (reference_time - observed_at).total_seconds()
            if age_seconds > args.max_book_age_seconds:
                stale_book += 1
                continue
            if book.tick_size is None or book.min_order_size is None:
                missing_metadata += 1
                continue
            tick_size = float(book.tick_size)
            venue_min_order_size = float(book.min_order_size)
            if tick_size <= 0.0 or venue_min_order_size <= 0.0:
                missing_metadata += 1
                continue
            asks = [(float(level.price), float(level.size)) for level in book.asks]
            make_plan = partial(
                plan_buy_order,
                prediction_id=int(prediction_id),
                event_id=None if event_id is None else str(event_id),
                target_date=target_date,
                station_id=station_id,
                statistic=statistic,
                market_id=market_id,
                token_id=str(token_id),
                bracket_label=bracket,
                probability_lcb=float(lcb),
                venue_min_order_size=venue_min_order_size,
                asks=asks,
                tick_size=tick_size,
                config_hash=config_hash,
                created_at=observed_at,
                best_bid=(
                    None if book.best_bid is None else float(book.best_bid.price)
                ),
            )

            row_policy, row_sizing = _sizing_for_drift(
                policy,
                sizing_policy,
                drift_multiplier,
            )
            plan = make_plan(policy=row_policy)
            if plan is None:
                no_fill += 1
                continue
            if row_sizing is not None:
                shares = size_order(plan, row_sizing)
                if shares <= 0.0:
                    no_size += 1
                    continue
                plan = make_plan(policy=replace(policy, max_shares=shares))
                if plan is None:
                    no_fill += 1
                    continue
            plans.append(plan)

        cutoff = datetime.now(UTC) if args.live_books else as_of
        if args.shadow_state:
            paper_positions, paper_pnls = store.shadow_portfolio(
                as_of=cutoff,
                exclude_run_id=run_id,
            )
            paper = build_paper_portfolio(
                paper_positions,
                paper_pnls,
                bankroll=args.bankroll,
                as_of=cutoff,
            )
        result = preflight_plans(
            plans,
            limits,
            state=None if paper is None else paper.state,
        )
        approved_notional = sum(item.decision.approved_notional for item in result.approved)

        print(
            f"run_id={run_id} as_of={as_of.isoformat()} target={target_date} "
            f"model={model} version={model_version} lead={lead_days} rows={len(rows)} "
            f"books_live={args.live_books} shadow_state={args.shadow_state} "
            f"plans={len(plans)} drift_paused={drift_paused} "
            f"drift_reduced={drift_reduced} "
            f"approved={len(result.approved)} rejected={len(result.rejected)} "
            f"notional={approved_notional:.4f}",
        )
        if drift_paused_by_reason:
            reasons = ",".join(
                f"{reason}:{count}"
                for reason, count in sorted(drift_paused_by_reason.items())
            )
            print(f"  drift_paused_reasons={reasons}")
        if paper is not None:
            print(
                f"  PAPER cutoff={cutoff.isoformat()} positions={paper.open_positions} "
                f"pnl={paper.realized_pnl:.4f} today={paper.realized_pnl_today:.4f} "
                f"equity={paper.current_equity:.2f} dd={paper.drawdown_fraction:.2%}",
            )
        for item in result.approved:
            plan = item.plan
            decision = item.decision
            assert item.intent is not None
            print(
                f"  APPROVE {plan.station_id} {plan.bracket_label:>16} "
                f"lcb={plan.probability_lcb:.3f} limit={item.intent.limit_price:.3f} "
                f"qty={item.intent.quantity:.2f} notional={decision.approved_notional:.2f} "
                f"edge={plan.expected_edge:+.3f} {decision.reason}",
            )
        for item in result.rejected:
            plan = item.plan
            print(
                f"  REJECT   {plan.station_id} {plan.bracket_label:>16} "
                f"edge={plan.expected_edge:+.3f} {item.decision.reason}",
            )
        print(
            f"summary plans={len(plans)} no_book={no_book} stale_book={stale_book} "
            f"missing_metadata={missing_metadata} no_fill={no_fill} no_size={no_size} "
            f"drift_paused={drift_paused} drift_reduced={drift_reduced} "
            f"drift_paused_reasons={dict(sorted(drift_paused_by_reason.items()))} "
            f"live_errors={len(live_errors)} "
            f"approved={len(result.approved)} rejected={len(result.rejected)} "
            f"total_notional={result.state.total_notional:.4f} "
            f"open_events={len(result.state.open_events)}",
        )
        if live_errors:
            for token, error in sorted(live_errors.items()):
                print(f"  live book error token={token}: {error}")

    if args.json_out is not None:
        report = {
            "run_id": run_id,
            "as_of": as_of.isoformat(),
            "target_date": target_date.isoformat(),
            "model": model,
            "model_version": model_version,
            "lead_days": int(lead_days),
            "config": config,
            "config_hash": config_hash,
            "limits": asdict(limits),
            "approved": [
                _intent_report(item, drift_applied.get(item.plan.prediction_id))
                for item in result.approved
            ],
            "rejected": [
                _intent_report(item, drift_applied.get(item.plan.prediction_id))
                for item in result.rejected
            ],
            "state": {
                "total_notional": result.state.total_notional,
                "open_events": sorted(result.state.open_events),
                "event_notional": dict(result.state.event_notional),
                "station_notional": dict(result.state.station_notional),
                "realized_pnl_today": result.state.realized_pnl_today,
                "drawdown_fraction": result.state.drawdown_fraction,
            },
            "paper": None
            if paper is None
            else {
                "as_of": cutoff.isoformat(),
                "bankroll": paper.bankroll,
                "open_positions": paper.open_positions,
                "realized_pnl": paper.realized_pnl,
                "realized_pnl_today": paper.realized_pnl_today,
                "peak_equity": paper.peak_equity,
                "current_equity": paper.current_equity,
                "drawdown_fraction": paper.drawdown_fraction,
            },
            "skipped": {
                "no_book": no_book,
                "stale_book": stale_book,
                "missing_metadata": missing_metadata,
                "no_fill": no_fill,
                "no_size": no_size,
                "drift_paused": drift_paused,
                "drift_paused_by_reason": dict(
                    sorted(drift_paused_by_reason.items())
                ),
                "drift_reduced": drift_reduced,
            },
            "live_book_errors": live_errors,
        }
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(report, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(f"wrote {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
