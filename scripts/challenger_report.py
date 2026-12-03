#!/usr/bin/env python
"""Score registered model versions on settled predictions and recommend a champion.

The report is read-only: it never mutates ``model_versions.status``. It uses the
latest prediction run per ``(model_version, target_date, lead_days)`` so repeated
daily snapshots do not overweight the same forecast. A version needs enough
complete settled ladders before it can be recommended. Promotion also requires
counterfactual execution evidence: every settled bracket is replayed against
the book stored at ``run.as_of`` under one common order policy, so the gate
measures forecast quality rather than whichever shadow orders happened to fill.
Every version score also carries a per-station breakdown (``stations``) so a
gain concentrated in one station is visible; a station with fewer than 10
settled ladders is flagged insufficient and reports no calibration slope.

Example:
    .venv/bin/python scripts/challenger_report.py --start 2026-11-10 \
        --min-ladders 30 --json
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from math import isfinite

from polyweather.data.clob import OrderBook
from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket, BracketKind, Unit
from polyweather.execution import OrderPolicy
from polyweather.models.challenger import (
    VersionScore,
    gate_recommendation,
    recommend_champion,
)
from polyweather.models.counterfactual import ReplayPrediction, replay_counterfactual
from polyweather.models.prediction_eval import (
    ScoredBracket,
    StationScore,
    summarize_predictions,
    summarize_stations,
)
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _fmt_value(value: float) -> str:
    return "-" if not isfinite(value) else f"{value:.4f}"


def _format_station(score: StationScore) -> str:
    metrics = score.metrics
    return (
        f"  station={score.station} ladders={score.n_ladders} "
        f"sufficient={str(score.sufficient).lower()} "
        f"brier={metrics['brier']:.4f} logloss={metrics['logloss']:.4f} "
        f"slope={_fmt_value(metrics['calibration_slope'])} "
        f"market_n={int(metrics['n_market'])} "
        f"skill={_fmt_value(metrics['skill'])}"
    )


def _scored_versions(
    rows: list[tuple[object, ...]],
) -> tuple[
    dict[str, list[ScoredBracket]],
    dict[str, int],
    dict[str, dict[str, int]],
]:
    """Return scored rows per version, the ladders behind them, and its ladders per station."""
    run_meta: dict[int, tuple[str, int]] = {}
    raw_groups: dict[int, dict[str, list[tuple[object, ...]]]] = defaultdict(
        lambda: defaultdict(list),
    )
    for row in rows:
        (
            run_id,
            model_version,
            lead_days,
            target_date,
            station_id,
            statistic,
            event_id,
            _bracket_label,
            _bracket_kind,
            _bracket_low,
            _bracket_high,
            _bracket_unit,
            _probability,
            _market_price,
            _market_source,
            _market_observed_at,
            _label_value,
            _label_unit,
            data_cutoff,
            *_extra,
        ) = row
        # Defense in depth: the SQL also enforces this PIT predicate.
        if data_cutoff is None or data_cutoff >= target_date:
            continue
        run_meta[int(run_id)] = (str(model_version), int(lead_days))
        group_key = str(event_id or f"{station_id}:{statistic}")
        raw_groups[int(run_id)][group_key].append(row)

    by_version: dict[str, list[ScoredBracket]] = defaultdict(list)
    ladders_by_version: dict[str, set[tuple[int, str]]] = defaultdict(set)
    ladders_by_version_station: dict[str, dict[str, int]] = defaultdict(
        lambda: defaultdict(int),
    )
    for run_id, run_groups in raw_groups.items():
        model_version, _lead_days = run_meta[run_id]
        for group_key, group_rows in run_groups.items():
            # Fail closed: a label missing or a unit mismatch anywhere in the
            # ladder excludes the whole group. Filtering rows first could leave
            # a partial ladder with exactly one survivor and bias the score.
            if any(row[16] is None or row[17] is None for row in group_rows):
                continue
            if any(row[11] != row[17] for row in group_rows):
                continue
            station = str(group_rows[0][4])
            scored_rows: list[ScoredBracket] = []
            for row in group_rows:
                (
                    _run_id,
                    _model_version,
                    _lead_days,
                    _target_date,
                    _station_id,
                    _statistic,
                    _event_id,
                    bracket_label,
                    bracket_kind,
                    bracket_low,
                    bracket_high,
                    bracket_unit,
                    probability,
                    market_price,
                    market_source,
                    market_observed_at,
                    label_value,
                    _label_unit,
                    _data_cutoff,
                    *_extra,
                ) = row
                bracket = Bracket(
                    label=bracket_label,
                    kind=BracketKind(bracket_kind),
                    low=bracket_low,
                    high=bracket_high,
                    unit=Unit(bracket_unit),
                )
                scored_rows.append(
                    ScoredBracket(
                        group=group_key,
                        label=bracket_label,
                        probability=float(probability),
                        outcome=bracket_contains(bracket, Decimal(label_value)),
                        market_price=None if market_price is None else float(market_price),
                        market_source=market_source,
                        market_observed_at=market_observed_at,
                        station=station,
                    ),
                )
            if sum(row.outcome for row in scored_rows) != 1:
                continue
            by_version[model_version].extend(scored_rows)
            ladders_by_version[model_version].add((run_id, group_key))
            ladders_by_version_station[model_version][station] += 1

    return (
        dict(by_version),
        {version: len(ladders) for version, ladders in ladders_by_version.items()},
        {
            version: dict(counts)
            for version, counts in ladders_by_version_station.items()
        },
    )


def _version_scores(
    by_version: dict[str, list[ScoredBracket]],
    ladders_by_version: dict[str, int],
    families: dict[str, str],
) -> list[VersionScore]:
    scores: list[VersionScore] = []
    for model_version, scored_rows in sorted(by_version.items()):
        metrics = summarize_predictions(scored_rows)
        scores.append(
            VersionScore(
                model_version=model_version,
                model_family=families.get(model_version, "unknown"),
                n_ladders=ladders_by_version[model_version],
                n_brackets=len(scored_rows),
                brier=metrics["brier"],
                logloss=metrics["logloss"],
                top1=metrics["top1"],
            ),
        )
    return scores


def _scores_from_rows(
    rows: list[tuple[object, ...]],
    families: dict[str, str],
) -> list[VersionScore]:
    by_version, ladders_by_version, _ = _scored_versions(rows)
    return _version_scores(by_version, ladders_by_version, families)


def _station_scores(
    by_version: dict[str, list[ScoredBracket]],
    ladders_by_version_station: dict[str, dict[str, int]],
) -> dict[str, list[StationScore]]:
    return {
        model_version: summarize_stations(
            scored_rows,
            n_ladders=ladders_by_version_station.get(model_version, {}),
        )
        for model_version, scored_rows in by_version.items()
    }


def _replay_rows(rows: list[tuple[object, ...]]) -> list[ReplayPrediction]:
    replay: list[ReplayPrediction] = []
    for row in rows:
        (
            run_id,
            model_version,
            _lead_days,
            target_date,
            station_id,
            statistic,
            event_id,
            bracket_label,
            bracket_kind,
            bracket_low,
            bracket_high,
            bracket_unit,
            _probability,
            _market_price,
            _market_source,
            _market_observed_at,
            label_value,
            label_unit,
            _data_cutoff,
            run_as_of,
            prediction_id,
            market_id,
            yes_token,
            probability_lcb,
        ) = row
        replay.append(
            ReplayPrediction(
                run_id=int(run_id),
                model_version=str(model_version),
                target_date=target_date,
                run_as_of=run_as_of,
                prediction_id=int(prediction_id),
                station_id=str(station_id),
                statistic=str(statistic),
                event_id=None if event_id is None else str(event_id),
                market_id=str(market_id),
                token_id=None if yes_token is None else str(yes_token),
                bracket=Bracket(
                    label=str(bracket_label),
                    kind=BracketKind(bracket_kind),
                    low=bracket_low,
                    high=bracket_high,
                    unit=Unit(bracket_unit),
                ),
                probability_lcb=float(probability_lcb),
                label_value=None if label_value is None else Decimal(label_value),
                label_unit=None if label_unit is None else Unit(label_unit),
            ),
        )
    return replay


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--start",
        type=date.fromisoformat,
        default=date(2026, 11, 10),
        help="first target date (default: forward-test start 2026-11-10)",
    )
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument("--min-ladders", type=int, default=30)
    parser.add_argument("--min-improvement", type=float, default=0.005)
    parser.add_argument(
        "--min-settled",
        type=int,
        default=30,
        help="minimum settled counterfactual trades required for promotion",
    )
    parser.add_argument(
        "--min-net-pnl",
        type=float,
        default=0.0,
        help="counterfactual net P&L must strictly exceed this value",
    )
    parser.add_argument(
        "--max-book-age-seconds",
        type=float,
        default=300.0,
        help="maximum age of the run-time book used for counterfactual replay",
    )
    parser.add_argument("--max-shares", type=float, default=100.0)
    parser.add_argument("--min-order-size", type=float, default=5.0)
    parser.add_argument("--min-edge", type=float, default=0.05)
    parser.add_argument("--fee-rate", type=float, default=0.05)
    parser.add_argument(
        "--family",
        default=None,
        help="only score this model_family (required for a scoped champion)",
    )
    parser.add_argument(
        "--lead",
        type=int,
        default=None,
        help="only score versions whose config lead_days matches",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--persist",
        action="store_true",
        help="append the scores and recommendation to model_evaluations",
    )
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must be on or before --end")
    if args.min_ladders < 1:
        parser.error("--min-ladders must be positive")
    if args.min_improvement < 0:
        parser.error("--min-improvement must be non-negative")
    if args.min_settled < 0:
        parser.error("--min-settled must be non-negative")
    if args.max_book_age_seconds <= 0:
        parser.error("--max-book-age-seconds must be positive")
    if args.max_shares <= 0:
        parser.error("--max-shares must be positive")
    if args.min_order_size < 0:
        parser.error("--min-order-size must be non-negative")
    if args.min_edge < 0:
        parser.error("--min-edge must be non-negative")
    if args.fee_rate < 0:
        parser.error("--fee-rate must be non-negative")
    if args.lead is not None and not 1 <= args.lead <= 7:
        parser.error("--lead must be in 1..7")
    if args.persist and (args.family is None or args.lead is None):
        parser.error("--persist requires --family and --lead for a scoped champion")

    with PostgresStore(args.dsn) as store:
        registry = store.conn.execute(
            """
            SELECT model_version, model_family, status,
                   NULLIF(config->>'lead_days', '')::int AS lead_days
            FROM model_versions
            WHERE (%s::text IS NULL OR model_family = %s)
              AND (%s::int IS NULL
                   OR NULLIF(config->>'lead_days', '')::int = %s)
            ORDER BY model_version
            """,
            (args.family, args.family, args.lead, args.lead),
        ).fetchall()
        families = {str(row[0]): str(row[1]) for row in registry}
        champions = [str(row[0]) for row in registry if row[2] == "champion"]
        rows = store.conn.execute(
            """
            WITH latest_labels AS (
                SELECT DISTINCT ON (station_id, date_local, statistic)
                    station_id, date_local, statistic, value, unit
                FROM settlement_labels
                WHERE source IN ('nws_cli', 'metar_routine')
                ORDER BY station_id, date_local, statistic,
                         CASE source WHEN 'nws_cli' THEN 0 ELSE 1 END,
                         computed_at DESC, revision DESC, label_id DESC
            ),
            chosen_runs AS (
                SELECT DISTINCT ON (r.model_version, r.target_date, r.lead_days)
                    r.run_id, r.target_date, r.model_version, r.lead_days,
                    r.as_of, m.data_cutoff
                FROM prediction_runs r
                JOIN model_versions m ON m.model_version = r.model_version
                WHERE r.target_date >= %s AND r.target_date <= %s
                  AND m.data_cutoff < r.target_date
                  AND (%s::text IS NULL OR m.model_family = %s)
                  AND (%s::int IS NULL
                       OR NULLIF(m.config->>'lead_days', '')::int = %s)
                ORDER BY r.model_version, r.target_date, r.lead_days,
                         r.as_of DESC, r.run_id DESC
            )
            SELECT r.run_id, r.model_version, r.lead_days, r.target_date,
                   p.station_id, p.statistic, p.event_id, p.bracket_label,
                   p.bracket_kind, p.bracket_low, p.bracket_high, p.bracket_unit,
                   p.probability, p.market_price, p.market_price_source,
                   p.market_price_observed_at, l.value, l.unit, r.data_cutoff,
                   r.as_of, p.prediction_id, p.market_id, p.yes_token,
                   p.probability_lcb
            FROM chosen_runs r
            JOIN bracket_predictions p ON p.run_id = r.run_id
            LEFT JOIN latest_labels l
              ON l.station_id = p.station_id
             AND l.date_local = r.target_date
             AND l.statistic = p.statistic
            ORDER BY r.model_version, r.run_id, p.station_id, p.statistic,
                     p.bracket_label
            """,
            (args.start, args.end, args.family, args.family, args.lead, args.lead),
        ).fetchall()
        book_cache: dict[tuple[str, datetime], tuple[datetime, OrderBook] | None] = {}

        def load_book(
            token_id: str,
            as_of: datetime,
        ) -> tuple[datetime, OrderBook] | None:
            key = (token_id, as_of)
            if key not in book_cache:
                book_cache[key] = store.latest_book(token_id, as_of=as_of)
            return book_cache[key]

        counterfactual = replay_counterfactual(
            _replay_rows(rows),
            load_book=load_book,
            policy=OrderPolicy(
                max_shares=args.max_shares,
                min_order_size=args.min_order_size,
                min_edge=args.min_edge,
                fee_rate=args.fee_rate,
            ),
            max_book_age_seconds=args.max_book_age_seconds,
        )

    by_version, ladders_by_version, ladders_by_version_station = _scored_versions(rows)
    station_scores = _station_scores(by_version, ladders_by_version_station)
    scores = [
        replace(score, **counterfactual.get(score.model_version, {}))
        for score in _version_scores(by_version, ladders_by_version, families)
    ]
    current_champion = champions[0] if champions else None
    recommendation = gate_recommendation(
        recommend_champion(
            scores,
            current_champion=current_champion,
            min_ladders=args.min_ladders,
            min_improvement=args.min_improvement,
        ),
        scores,
        min_settled=args.min_settled,
        min_net_pnl=args.min_net_pnl,
    )
    persisted = 0
    if args.persist:
        evaluated_at = datetime.now(UTC)
        with PostgresStore(args.dsn) as store:
            for score in scores:
                store.record_model_evaluation(
                    model_version=score.model_version,
                    window_start=args.start,
                    window_end=args.end,
                    n_ladders=score.n_ladders,
                    n_brackets=score.n_brackets,
                    brier=score.brier,
                    logloss=score.logloss,
                    top1=score.top1,
                    is_best=score.model_version == recommendation.best_version,
                    promote=(
                        recommendation.promote
                        and score.model_version == recommendation.best_version
                    ),
                    current_champion=current_champion,
                    reason=recommendation.reason,
                    n_decisions=score.n_decisions,
                    n_orders=score.n_orders,
                    n_filled=score.n_filled,
                    n_settled=score.n_settled,
                    notional=score.notional,
                    fees=score.fees,
                    net_pnl=score.net_pnl,
                    wins=score.wins,
                    roi=score.roi,
                    fill_rate=score.fill_rate,
                    avg_slippage=score.avg_slippage,
                    evaluated_at=evaluated_at,
                )
                persisted += 1
            store.commit()
    if args.json:
        print(
            json.dumps(
                {
                    "start": args.start.isoformat(),
                    "end": args.end.isoformat(),
                    "min_ladders": args.min_ladders,
                    "min_improvement": args.min_improvement,
                    "min_settled": args.min_settled,
                    "min_net_pnl": args.min_net_pnl,
                    "counterfactual_policy": {
                        "max_shares": args.max_shares,
                        "min_order_size": args.min_order_size,
                        "min_edge": args.min_edge,
                        "fee_rate": args.fee_rate,
                        "max_book_age_seconds": args.max_book_age_seconds,
                    },
                    "family": args.family,
                    "lead": args.lead,
                    "scores": [
                        {
                            **asdict(score),
                            "stations": [
                                station.as_record()
                                for station in station_scores.get(score.model_version, [])
                            ],
                        }
                        for score in scores
                    ],
                    "recommendation": asdict(recommendation),
                    "persisted": persisted,
                },
                indent=2,
            ),
        )
    else:
        print(
            f"window={args.start}..{args.end} min_ladders={args.min_ladders} "
            f"min_improvement={args.min_improvement:.4f} "
            f"min_settled={args.min_settled} min_net_pnl={args.min_net_pnl:.4f} "
            f"family={args.family} lead={args.lead}",
        )
        for score in scores:
            print(
                f"version={score.model_version} family={score.model_family} "
                f"ladders={score.n_ladders} brackets={score.n_brackets} "
                f"brier={score.brier:.4f} logloss={score.logloss:.4f} "
                f"top1={score.top1:.3f} settled={score.n_settled} "
                f"pnl={score.net_pnl:.4f} roi={score.roi:.2%} "
                f"fill={score.fill_rate:.2%}",
            )
            for station_score in station_scores.get(score.model_version, []):
                print(_format_station(station_score))
        print(
            f"current={recommendation.current_champion} "
            f"best={recommendation.best_version} "
            f"promote={recommendation.promote} reason={recommendation.reason} "
            f"persisted={persisted}",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
