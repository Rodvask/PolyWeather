#!/usr/bin/env python
"""Paper-fill a persisted prediction run against stored L2 books.

This does not place orders. For each bracket it evaluates both sides: ``YES``
walks the stored ask ladder with the point probability and the ``p_lcb`` gate,
and ``NO`` walks the mirror of the YES bid ladder (``1 - bid``, the documented
relative-value complement) with ``1 - p`` and the ``1 - p_ucb`` gate. The side
with the higher net edge after fees is kept, and only the best executable
bracket per event is a ``BUY``; correlated alternatives are marked
``DUPLICATE_EVENT``. A NO side that no book can price is counted as
``NO_BOOK`` and never inferred. A BUY
already held for the same event/target in any run or model is also suppressed
unless ``--allow-existing-buys`` is given for independent research. Run
``collect.py`` and ``predict_brackets.py --persist`` first; this script only
evaluates the persisted run. By default it rejects decisions taken after the
station-local 15:00 cutoff plus the scheduler grace, so paper fills stay
point-in-time; ``--no-decision-cutoff`` keeps late books for audit only.
``--drift-latest``/``--drift-json`` apply the scope-local drift multiplier to
the share cap; a missing scope pauses that row and a stale report is rejected.

Example:
    .venv/bin/python scripts/shadow_fills.py --run-id 27 \
        --max-book-age-seconds 300 --json-out artifacts/shadow/run27.json
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import partial
from pathlib import Path

from polyweather.domain.shadow import ShadowDecision
from polyweather.execution import OrderPlan, OrderPolicy, execute_paper, plan_buy_order
from polyweather.execution.relative_value import no_ask_ladder_from_yes_bids
from polyweather.models.drift_source import (
    DriftReport,
    load_drift_report,
    load_latest_drift_report,
    validate_drift_age,
)
from polyweather.models.economics import PaperFill
from polyweather.models.evaluation import station_decision_cutoff
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _select_event_winners(decisions: list[dict[str, object]]) -> int:
    """Keep only the best BUY per event; mark the rest duplicates.

    Brackets in one temperature event are mutually exclusive and correlated.
    Counting several of them as independent trades would overstate capacity and
    violate the one-YES-per-event rule used by the closed-market benchmark.
    """
    groups: dict[str, list[dict[str, object]]] = {}
    for record in decisions:
        groups.setdefault(str(record["event_key"]), []).append(record)
    winners = 0
    for group in groups.values():
        candidates = [record for record in group if record["decision"] == "BUY"]
        if not candidates:
            continue
        best = max(candidates, key=lambda record: float(record["net_edge"]))
        for record in candidates:
            if record is not best:
                record["decision"] = "DUPLICATE_EVENT"
        winners += 1
    return winners


def _suppress_prior_buys(
    decisions: list[dict[str, object]],
    prior_event_keys: set[str],
) -> int:
    """Mark new BUYs for already-held events as duplicates.

    The one-YES-per-event rule must hold across repeated cycles, not only
    inside one run. A forced refresh for the same target/model must not add a
    second exposure for an event that already has a BUY.
    """
    suppressed = 0
    for record in decisions:
        if record["decision"] == "BUY" and record["event_key"] in prior_event_keys:
            record["decision"] = "DUPLICATE_EVENT"
            suppressed += 1
    return suppressed


def _prior_buy_event_keys(
    store: PostgresStore,
    *,
    target_date: date,
    run_id: int,
    config_hash: str,
) -> set[str]:
    """Return event keys already held for the target date.

    Identical rows from the same run/config are excluded: those are idempotent
    reruns, not a second exposure. Other runs, models, or a different config
    must not open the same event twice.
    """
    rows = store.conn.execute(
        """
        SELECT DISTINCT coalesce(
            d.event_id,
            d.station_id || '|' || d.statistic || '|' || r.target_date::text
        )
        FROM shadow_decisions d
        JOIN prediction_runs r ON r.run_id = d.run_id
        WHERE d.decision = 'BUY'
          AND r.target_date = %s
          AND (d.run_id <> %s OR d.config_hash <> %s)
        """,
        (target_date, run_id, config_hash),
    ).fetchall()
    return {str(row[0]) for row in rows}


def _is_late_decision(
    *,
    as_of: datetime,
    target_date: date,
    station_id: str,
    cutoff_hour: int = 15,
    grace_minutes: int = 15,
) -> bool:
    """Return whether a paper decision was taken after the station cutoff."""
    cutoff = station_decision_cutoff(
        target_date,
        station_id,
        cutoff_hour=cutoff_hour,
        grace_minutes=grace_minutes,
    )
    return as_of > cutoff


def _book_rejection_reason(
    *,
    best_bid: float | None,
    best_bid_size: float,
    best_ask: float | None,
    best_ask_size: float,
    accepting_orders: bool | None,
    closed: bool | None,
    max_spread_cents: float | None = None,
) -> str | None:
    """Return why a stored YES book is not executable, or ``None``.

    A missing or zero-size bid is not a cheap ask: one-sided books can show a
    floor-price ask with no counterparty and must not become paper BUYs.
    Crossed books and markets that had stopped accepting orders at the snapshot
    are equally unusable.
    """
    if accepting_orders is None or closed is None:
        return "missing_metadata"
    if closed or not accepting_orders:
        return "market_not_accepting"
    if (
        best_bid is None
        or best_bid <= 0.0
        or best_bid_size <= 0.0
        or best_ask is None
        or best_ask <= 0.0
        or best_ask_size <= 0.0
    ):
        return "one_sided_book"
    if best_bid >= best_ask:
        return "crossed_book"
    if max_spread_cents is not None and (best_ask - best_bid) * 100.0 > max_spread_cents:
        return "wide_spread"
    return None


@dataclass(frozen=True, slots=True)
class NoSidePricing:
    """Mirrored NO pricing for one bracket: its ask ladder, point and gate."""

    asks: list[tuple[float, float]]
    probability: float
    probability_lcb: float
    ask_source: str = "yes_bid_complement"


@dataclass(frozen=True, slots=True)
class SideCandidate:
    """One evaluated side of a bracket with its executable paper fill."""

    side: str
    probability: float
    probability_lcb: float
    ask_source: str
    best_ask: float
    ask_depth: float
    fill: PaperFill
    net_edge: float
    decision: str


def _no_side_pricing(
    *,
    probability: float,
    probability_ucb: float | None,
    bids: Iterable[tuple[float, float]],
) -> tuple[NoSidePricing | None, str]:
    """Price the NO side of a bracket from the YES bid ladder.

    The collector subscribes only YES tokens, so a NO ask is the documented
    relative-value complement of the YES bid: price ``1 - bid`` with the same
    size, and the taker fee is charged on the NO price. The conservative gate is
    ``1 - p_ucb``. Returns ``missing_ucb`` when the run has no upper bound and
    ``NO_BOOK`` when the book has no usable bid; the side is never priced from
    another source.
    """
    if probability_ucb is None:
        return None, "missing_ucb"
    asks = no_ask_ladder_from_yes_bids(bids)
    if not asks:
        return None, "NO_BOOK"
    return (
        NoSidePricing(
            asks=asks,
            probability=1.0 - probability,
            probability_lcb=1.0 - probability_ucb,
        ),
        "",
    )


def _side_candidate(
    *,
    side: str,
    probability: float,
    probability_lcb: float,
    asks: list[tuple[float, float]] | None,
    ask_source: str,
    make_plan: Callable[..., OrderPlan | None],
    policy: OrderPolicy,
    fee_rate: float,
    min_order_size: float,
) -> tuple[SideCandidate | None, str]:
    """Plan, gate and fill one side of a bracket.

    ``plan_buy_order`` enforces ``policy.min_edge`` on ``probability_lcb``, so a
    side below the gate returns no plan; ``_plan_with_diagnostics`` rebuilds that
    fill with a zero-edge policy so the report keeps its ``NO_EDGE``
    counterfactual without ever turning it into a BUY. The returned status is
    machine-readable and empty on success.
    """
    if asks is None:
        return None, "side_unavailable"
    plan, rejection_reasons = _plan_with_diagnostics(make_plan, policy)
    if plan is None:
        return None, rejection_reasons[0] if rejection_reasons else "unknown"
    execution = execute_paper(
        plan,
        asks,
        fee_rate=fee_rate,
        min_order_size=min_order_size,
    )
    if execution is None:
        return None, "execution_none"
    return (
        SideCandidate(
            side=side,
            probability=probability,
            probability_lcb=probability_lcb,
            ask_source=ask_source,
            best_ask=min(price for price, _ in asks),
            ask_depth=sum(size for _, size in asks),
            fill=execution.fill,
            net_edge=execution.net_edge,
            decision="BUY" if execution.net_edge >= policy.min_edge else "NO_EDGE",
        ),
        "",
    )


def _preferred_side(candidates: list[SideCandidate]) -> SideCandidate | None:
    """Return the side with the higher net expected edge after fees.

    A tie keeps the first candidate, and YES is evaluated first, so an equal
    edge never prefers the mirrored side.
    """
    return max(candidates, key=lambda candidate: candidate.net_edge, default=None)


def _drift_multiplier(
    drift_report: DriftReport | None,
    *,
    station_id: str,
    model: str,
    statistic: str,
    lead_days: int,
) -> tuple[float, str | None]:
    """Return the scope-local drift multiplier and reason.

    No report means full size. A supplied report fails closed for a missing
    scope, matching preflight.
    """
    if drift_report is None:
        return 1.0, None
    return drift_report.index.multiplier(
        station_id=station_id,
        model=model,
        statistic=statistic,
        lead_days=lead_days,
    )


def _policy_for_drift(policy: OrderPolicy, multiplier: float) -> OrderPolicy:
    """Scale the fixed share cap; never exceed the configured maximum."""
    if multiplier >= 1.0:
        return policy
    return replace(policy, max_shares=policy.max_shares * multiplier)


def _plan_with_diagnostics(
    make_plan: Callable[..., OrderPlan | None],
    policy: OrderPolicy,
) -> tuple[OrderPlan | None, list[str]]:
    """Plan above the edge gate, or rebuild the below-gate fill for reporting.

    ``plan_buy_order`` enforces ``min_edge``, so a row below it has no order
    plan. The shadow report still needs that fill to persist its ``NO_EDGE``
    counterfactual, so the same ladder is planned again with a zero-edge policy;
    the returned plan is never a BUY at the configured edge. Other rejections
    (no asks, thin depth, ...) are returned unchanged.
    """
    reasons: list[str] = []
    plan = make_plan(policy=policy, rejection_reasons=reasons)
    if plan is not None:
        return plan, []
    if reasons[:1] != ["edge_below_min"]:
        return None, reasons
    diagnostic: list[str] = []
    rebuilt = make_plan(
        policy=replace(policy, min_edge=0.0),
        rejection_reasons=diagnostic,
    )
    if rebuilt is None:
        return None, diagnostic or reasons
    return rebuilt, []


def _drift_config(
    drift_report: DriftReport,
    *,
    source: str,
    path: str | None,
    max_age_days: int,
) -> dict[str, object]:
    """Describe the applied drift snapshot in the persisted decision config."""
    return {
        "drift_source": source,
        "drift_json": path,
        "drift_report_hash": drift_report.report_hash,
        "drift_report_start": drift_report.start.isoformat(),
        "drift_report_end": drift_report.end.isoformat(),
        "max_drift_age_days": max_age_days,
    }


def _all_rows_missing_drift_scope(
    *,
    drift_candidates: int,
    drift_paused: int,
    decisions: int,
    paused_by_reason: dict[str, int],
) -> bool:
    """Return whether every evaluated row failed only for missing scopes."""
    return (
        drift_candidates > 0
        and drift_paused == drift_candidates
        and decisions == 0
        and paused_by_reason == {"drift_scope_missing": drift_paused}
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument("--max-book-age-seconds", type=float, default=300.0)
    parser.add_argument(
        "--decision-cutoff-hour",
        type=int,
        default=15,
        help="station-local decision cutoff hour (default: 15)",
    )
    parser.add_argument(
        "--cutoff-grace-minutes",
        type=int,
        default=15,
        help="minutes after the cutoff accepted for scheduler latency (default: 15)",
    )
    parser.add_argument(
        "--no-decision-cutoff",
        action="store_true",
        help="keep late books for audit; never use for the paper portfolio",
    )
    parser.add_argument(
        "--max-spread-cents",
        type=float,
        default=None,
        help="reject a book whose best_bid/best_ask spread exceeds this many cents",
    )
    parser.add_argument("--max-shares", type=float, default=100.0)
    parser.add_argument("--min-order-size", type=float, default=5.0)
    parser.add_argument("--min-edge", type=float, default=0.05)
    parser.add_argument("--fee-rate", type=float, default=0.05)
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
        "--statistics",
        default="highest",
        help="comma-separated highest/lowest to evaluate (default: highest)",
    )
    parser.add_argument(
        "--persist",
        action="store_true",
        help="append decisions to shadow_decisions (idempotent per run/config)",
    )
    parser.add_argument(
        "--allow-existing-buys",
        action="store_true",
        help=(
            "do not suppress a BUY already held for the target; "
            "use for independent A/B research, not for the paper portfolio"
        ),
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="optional JSON report path",
    )
    args = parser.parse_args()
    if args.max_book_age_seconds <= 0:
        parser.error("--max-book-age-seconds must be positive")
    if not 0 <= args.decision_cutoff_hour <= 23:
        parser.error("--decision-cutoff-hour must be in 0..23")
    if args.cutoff_grace_minutes < 0:
        parser.error("--cutoff-grace-minutes must be non-negative")
    if args.max_spread_cents is not None and args.max_spread_cents < 0:
        parser.error("--max-spread-cents must be non-negative")
    if args.max_shares <= 0:
        parser.error("--max-shares must be positive")
    if args.min_order_size < 0:
        parser.error("--min-order-size must be non-negative")
    if args.min_edge < 0:
        parser.error("--min-edge must be non-negative")
    if args.fee_rate < 0:
        parser.error("--fee-rate must be non-negative")
    if args.max_drift_age_days < 0:
        parser.error("--max-drift-age-days must be non-negative")
    statistics = {value.strip() for value in args.statistics.split(",") if value.strip()}
    invalid_statistics = statistics - {"highest", "lowest"}
    if invalid_statistics:
        parser.error(f"invalid statistics: {sorted(invalid_statistics)}")
    if not statistics:
        parser.error("--statistics cannot be empty")

    drift_report: DriftReport | None = None
    if args.drift_json is not None:
        try:
            drift_report = load_drift_report(args.drift_json)
        except (OSError, TypeError, ValueError) as exc:
            parser.error(f"--drift-json: {exc}")

    policy = OrderPolicy(
        max_shares=args.max_shares,
        min_order_size=args.min_order_size,
        min_edge=args.min_edge,
        fee_rate=args.fee_rate,
    )
    config: dict[str, object] = {
        "logic_version": 6,
        "max_book_age_seconds": args.max_book_age_seconds,
        "max_spread_cents": args.max_spread_cents,
        "max_shares": args.max_shares,
        "min_order_size": args.min_order_size,
        "min_edge": args.min_edge,
        "fee_rate": args.fee_rate,
        "limit_price_rule": "floor_tick_min(max_price, probability_lcb)",
        "tick_source": "market_snapshots_point_in_time",
        "min_order_size_source": "venue_book",
        "share_decimals": 2,
        "selection": "best_net_edge_per_event",
        "side_selection": "best_net_edge_per_bracket",
        "sides": ["YES", "NO"],
        "no_ask_rule": "1 - yes_bid (relative_value mirror, fee on the NO price)",
        "edge_gate": "plan_buy_order_min_edge",
        "max_depth_fraction": policy.max_depth_fraction,
        "max_impact_ticks": policy.max_impact_ticks,
        "statistics": sorted(statistics),
        "allow_existing_buys": args.allow_existing_buys,
        "decision_cutoff": not args.no_decision_cutoff,
        "decision_cutoff_hour": args.decision_cutoff_hour,
        "cutoff_grace_minutes": args.cutoff_grace_minutes,
    }
    if drift_report is not None:
        config.update(
            _drift_config(
                drift_report,
                source="json",
                path=str(args.drift_json),
                max_age_days=args.max_drift_age_days,
            )
        )
    config_hash = payload_hash(config)

    with PostgresStore(args.dsn) as store:
        if args.run_id is None:
            row = store.conn.execute(
                "SELECT max(run_id) FROM prediction_runs",
            ).fetchone()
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
            try:
                drift_report = load_latest_drift_report(
                    store,
                    as_of=as_of.date(),
                    max_age_days=args.max_drift_age_days,
                )
            except ValueError as exc:
                print(f"drift-latest rejected: {exc}")
                return 2
            if drift_report is None:
                print(
                    "no complete drift report within PIT/freshness bounds "
                    f"for as_of={as_of.date()} max_age_days={args.max_drift_age_days}",
                )
                return 2
            config.update(
                _drift_config(
                    drift_report,
                    source="latest",
                    path=None,
                    max_age_days=args.max_drift_age_days,
                )
            )
            config_hash = payload_hash(config)
        if drift_report is not None and not args.drift_latest:
            try:
                validate_drift_age(
                    report_end=drift_report.end,
                    as_of=as_of.date(),
                    max_age_days=args.max_drift_age_days,
                )
            except ValueError as exc:
                print(f"drift report rejected: {exc}")
                return 2
        rows = store.conn.execute(
            """
            SELECT prediction_id, station_id, statistic, market_id, yes_token,
                   bracket_label, probability, probability_lcb, probability_ucb,
                   event_id
            FROM bracket_predictions
            WHERE run_id = %s AND statistic = ANY(%s)
            ORDER BY station_id, statistic, bracket_label
            """,
            (run_id, sorted(statistics)),
        ).fetchall()

        print(
            f"run_id={run_id} as_of={as_of.isoformat()} target={target_date} "
            f"model={model} version={model_version} rows={len(rows)} "
            f"statistics={','.join(sorted(statistics))} "
            f"max_book_age={args.max_book_age_seconds:.0f}s",
        )
        decisions: list[dict[str, object]] = []
        no_book = 0
        stale_book = 0
        late_book = 0
        missing_metadata = 0
        no_fill = 0
        no_fill_reasons: dict[str, int] = {}
        executable_books = 0
        executable_no_books = 0
        side_skipped: Counter[str] = Counter()
        drift_paused = 0
        drift_reduced = 0
        drift_candidates = 0
        drift_paused_by_reason: dict[str, int] = {}
        rejected_books: dict[str, int] = {
            "one_sided_book": 0,
            "crossed_book": 0,
            "market_not_accepting": 0,
            "wide_spread": 0,
        }
        for (
            prediction_id,
            station_id,
            statistic,
            market_id,
            token_id,
            bracket,
            probability,
            lcb,
            ucb,
            event_id,
        ) in rows:
            if not token_id:
                no_book += 1
                continue
            if not args.no_decision_cutoff and _is_late_decision(
                as_of=as_of,
                target_date=target_date,
                station_id=station_id,
                cutoff_hour=args.decision_cutoff_hour,
                grace_minutes=args.cutoff_grace_minutes,
            ):
                late_book += 1
                continue
            book_row = store.latest_book(token_id, as_of=as_of)
            if book_row is None:
                no_book += 1
                continue
            observed_at, book = book_row
            age_seconds = (as_of - observed_at).total_seconds()
            if age_seconds > args.max_book_age_seconds:
                stale_book += 1
                continue
            market_meta = store.conn.execute(
                """
                SELECT ms.accepting_orders, ms.closed
                FROM market_snapshots ms
                JOIN event_snapshots es ON es.snapshot_id = ms.event_snapshot_id
                WHERE ms.market_id = %s AND es.observed_at <= %s
                ORDER BY es.observed_at DESC, ms.snapshot_id DESC
                LIMIT 1
                """,
                (book.market, observed_at),
            ).fetchone()
            accepting_orders, market_closed = (None, None) if market_meta is None else market_meta
            rejection = _book_rejection_reason(
                best_bid=(None if book.best_bid is None else float(book.best_bid.price)),
                best_bid_size=(0.0 if book.best_bid is None else float(book.best_bid.size)),
                best_ask=(None if book.best_ask is None else float(book.best_ask.price)),
                best_ask_size=(0.0 if book.best_ask is None else float(book.best_ask.size)),
                accepting_orders=accepting_orders,
                closed=market_closed,
                max_spread_cents=args.max_spread_cents,
            )
            if rejection is not None and rejection != "one_sided_book":
                if rejection == "missing_metadata":
                    missing_metadata += 1
                else:
                    rejected_books[rejection] += 1
                continue
            if rejection == "one_sided_book":
                # The YES leg has no counterparty on one side, but the mirror of
                # its bid ladder can still price a NO buy.
                rejected_books["one_sided_book"] += 1
            asks = [(float(level.price), float(level.size)) for level in book.asks]
            if book.tick_size is None or book.min_order_size is None:
                missing_metadata += 1
                continue
            tick_size = float(book.tick_size)
            venue_min_order_size = float(book.min_order_size)
            if tick_size <= 0.0 or venue_min_order_size <= 0.0:
                missing_metadata += 1
                continue
            no_pricing, no_reason = _no_side_pricing(
                probability=float(probability),
                probability_ucb=None if ucb is None else float(ucb),
                bids=[(float(level.price), float(level.size)) for level in book.bids],
            )
            if no_reason:
                side_skipped[no_reason] += 1
            yes_available = rejection is None
            if not yes_available and no_pricing is None:
                continue
            drift_candidates += 1
            drift_multiplier, drift_reason = _drift_multiplier(
                drift_report,
                station_id=str(station_id),
                model=str(model),
                statistic=str(statistic),
                lead_days=int(lead_days),
            )
            if drift_multiplier <= 0.0:
                drift_paused += 1
                reason = drift_reason or "unknown"
                drift_paused_by_reason[reason] = drift_paused_by_reason.get(reason, 0) + 1
                continue
            if drift_multiplier < 1.0:
                drift_reduced += 1
            if yes_available:
                executable_books += 1
            if no_pricing is not None:
                executable_no_books += 1
            row_policy = _policy_for_drift(policy, drift_multiplier)
            best_bid = None if book.best_bid is None else float(book.best_bid.price)
            best_ask = None if book.best_ask is None else float(book.best_ask.price)
            row_plan = partial(
                plan_buy_order,
                prediction_id=int(prediction_id),
                event_id=None if event_id is None else str(event_id),
                target_date=target_date,
                station_id=station_id,
                statistic=statistic,
                market_id=market_id,
                token_id=token_id,
                bracket_label=bracket,
                venue_min_order_size=venue_min_order_size,
                tick_size=tick_size,
                config_hash=config_hash,
                created_at=as_of,
            )
            sides: list[tuple[str, float, float, list[tuple[float, float]], str, float | None]] = []
            if yes_available:
                sides.append(("YES", float(probability), float(lcb), asks, "book", best_bid))
            if no_pricing is not None:
                sides.append(
                    (
                        "NO",
                        no_pricing.probability,
                        no_pricing.probability_lcb,
                        no_pricing.asks,
                        no_pricing.ask_source,
                        None if best_ask is None else 1.0 - best_ask,
                    ),
                )
            candidates: list[SideCandidate] = []
            side_rejected: list[str] = []
            for side, side_probability, side_lcb, side_asks, ask_source, side_bid in sides:
                candidate, reason = _side_candidate(
                    side=side,
                    probability=side_probability,
                    probability_lcb=side_lcb,
                    asks=side_asks,
                    ask_source=ask_source,
                    make_plan=partial(
                        row_plan,
                        probability_lcb=side_lcb,
                        asks=side_asks,
                        best_bid=side_bid,
                    ),
                    policy=row_policy,
                    fee_rate=args.fee_rate,
                    min_order_size=args.min_order_size,
                )
                if candidate is None:
                    side_rejected.append(reason)
                else:
                    candidates.append(candidate)
            best = _preferred_side(candidates)
            if best is None:
                no_fill += 1
                actionable = [reason for reason in side_rejected if reason != "side_unavailable"]
                reason = actionable[0] if actionable else "unknown"
                no_fill_reasons[reason] = no_fill_reasons.get(reason, 0) + 1
                continue
            event_key = event_id or f"{station_id}|{statistic}|{target_date.isoformat()}"
            record = {
                "prediction_id": int(prediction_id),
                "event_id": event_id,
                "event_key": event_key,
                "station_id": station_id,
                "statistic": statistic,
                "market_id": market_id,
                "token_id": token_id,
                "side": best.side,
                "ask_source": best.ask_source,
                "bracket": bracket,
                "probability": best.probability,
                "probability_lcb": best.probability_lcb,
                "book_observed_at": observed_at.isoformat(),
                "book_age_seconds": age_seconds,
                "best_ask": best.best_ask,
                "ask_depth": best.ask_depth,
                "fill_shares": best.fill.shares,
                "fill_average_price": best.fill.average_price,
                "fill_notional": best.fill.notional,
                "fill_fee": best.fill.fee,
                "fee_per_share": best.fill.fee_per_share,
                "net_edge": best.net_edge,
                "decision": best.decision,
                "drift_multiplier": (None if drift_report is None else drift_multiplier),
                "drift_reason": drift_reason,
            }
            decisions.append(record)

        buys = _select_event_winners(decisions)
        prior_buy_events = (
            set()
            if args.allow_existing_buys
            else _prior_buy_event_keys(
                store,
                target_date=target_date,
                run_id=run_id,
                config_hash=config_hash,
            )
        )
        cross_run_duplicates = _suppress_prior_buys(decisions, prior_buy_events)
        buys -= cross_run_duplicates
        duplicate_brackets = sum(
            1 for record in decisions if record["decision"] == "DUPLICATE_EVENT"
        )
        buy_sides: Counter[str] = Counter(
            str(record["side"]) for record in decisions if record["decision"] == "BUY"
        )
        total_notional = sum(
            float(record["fill_notional"]) for record in decisions if record["decision"] == "BUY"
        )
        total_fee = sum(
            float(record["fill_fee"]) for record in decisions if record["decision"] == "BUY"
        )
        for record in decisions:
            print(
                f"  {record['station_id']} {record['bracket']:>16} "
                f"{record['side']:<3} "
                f"p={record['probability']:.3f} "
                f"lcb={record['probability_lcb']:.3f} "
                f"ask={record['best_ask']} depth={record['ask_depth']:.1f} "
                f"fill={record['fill_average_price']:.3f} "
                f"shares={record['fill_shares']:.2f} "
                f"fee/sh={record['fee_per_share']:.4f} "
                f"net={record['net_edge']:+.3f} {record['decision']}",
            )

        persisted = 0
        if args.persist:
            shadow_rows = [
                ShadowDecision(
                    run_id=run_id,
                    prediction_id=int(record["prediction_id"]),
                    config_hash=config_hash,
                    config=config,
                    event_id=(None if record["event_id"] is None else str(record["event_id"])),
                    station_id=str(record["station_id"]),
                    statistic=str(record["statistic"]),
                    market_id=str(record["market_id"]),
                    yes_token=str(record["token_id"]),
                    bracket_label=str(record["bracket"]),
                    probability=float(record["probability"]),
                    probability_lcb=float(record["probability_lcb"]),
                    book_observed_at=datetime.fromisoformat(str(record["book_observed_at"])),
                    best_ask=(None if record["best_ask"] is None else float(record["best_ask"])),
                    fill_shares=float(record["fill_shares"]),
                    fill_average_price=float(record["fill_average_price"]),
                    fill_notional=float(record["fill_notional"]),
                    fill_fee=float(record["fill_fee"]),
                    fee_per_share=float(record["fee_per_share"]),
                    net_edge=float(record["net_edge"]),
                    decision=str(record["decision"]),
                    side=str(record["side"]),
                    drift_multiplier=(
                        None
                        if record["drift_multiplier"] is None
                        else float(record["drift_multiplier"])
                    ),
                    drift_reason=(
                        None if record["drift_reason"] is None else str(record["drift_reason"])
                    ),
                )
                for record in decisions
            ]
            persisted = store.record_shadow_decisions(shadow_rows)
            store.commit()
            print(
                f"persisted={persisted} config_hash={config_hash} rows={len(shadow_rows)}",
            )

    no_fill_reasons = dict(sorted(no_fill_reasons.items()))
    side_skipped_counts = dict(sorted(side_skipped.items()))
    buy_side_counts = dict(sorted(buy_sides.items()))
    print(
        f"summary rows={len(rows)} decisions={len(decisions)} "
        f"executable_books={executable_books} "
        f"executable_no_books={executable_no_books} "
        f"no_side_skipped={side_skipped_counts} "
        f"buy_sides={buy_side_counts} no_book={no_book} "
        f"stale_book={stale_book} late_book={late_book} "
        f"missing_metadata={missing_metadata} "
        f"one_sided_book={rejected_books['one_sided_book']} "
        f"crossed_book={rejected_books['crossed_book']} "
        f"market_not_accepting={rejected_books['market_not_accepting']} "
        f"wide_spread={rejected_books['wide_spread']} "
        f"no_fill={no_fill} no_fill_reasons={no_fill_reasons} buys={buys} "
        f"duplicate_brackets={duplicate_brackets} "
        f"cross_run_duplicates={cross_run_duplicates} persisted={persisted} "
        f"drift_paused={drift_paused} drift_reduced={drift_reduced} "
        f"drift_paused_reasons={drift_paused_by_reason} "
        f"notional={total_notional:.4f} fee={total_fee:.4f}",
    )
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "as_of": as_of.isoformat(),
                    "target_date": target_date.isoformat(),
                    "model": model,
                    "model_version": model_version,
                    "config": config,
                    "config_hash": config_hash,
                    "persisted": persisted,
                    "executable_books": executable_books,
                    "executable_no_books": executable_no_books,
                    "no_side_skipped": side_skipped_counts,
                    "buy_sides": buy_side_counts,
                    "rejected_books": rejected_books,
                    "no_fill": no_fill,
                    "no_fill_reasons": no_fill_reasons,
                    "late_book": late_book,
                    "cross_run_duplicates": cross_run_duplicates,
                    "drift_paused": drift_paused,
                    "drift_reduced": drift_reduced,
                    "drift_paused_by_reason": drift_paused_by_reason,
                    "decisions": decisions,
                },
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        print(f"wrote {args.json_out}")
    if _all_rows_missing_drift_scope(
        drift_candidates=drift_candidates,
        drift_paused=drift_paused,
        decisions=len(decisions),
        paused_by_reason=drift_paused_by_reason,
    ):
        print(
            "error: every executable row was paused because the drift report "
            "has no matching scope; regenerate the report",
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
