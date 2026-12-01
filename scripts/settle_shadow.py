#!/usr/bin/env python
"""Settle persisted shadow decisions against the latest settlement labels.

Only rows whose target date has a usable label are updated. A label is chosen
with the same precedence as ``evaluate_predictions.py``: NWS CLI first, then
routine METAR. Outcomes are computed for every bracket in a run/event group and
only groups with exactly one winning bracket are settled; zero or multiple
winners mean the ladder is incomplete or overlapping. A ``YES`` buy wins when
its bracket wins and a ``NO`` buy wins when it does not, so the persisted
``side`` decides the contract's outcome and the stored ``outcome`` is always
"the traded side won". P&L is recorded only for the selected ``BUY``;
``NO_EDGE`` and ``DUPLICATE_EVENT`` rows keep their counterfactual outcome but
no P&L. The chosen ``label_id`` and label
``computed_at`` are persisted on the decision; ``--resettle`` recomputes
already-settled decisions so a later CLI or METAR correction cannot leave stale
paper P&L or a wall-clock settlement time.
"""

from __future__ import annotations

import argparse
import os
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal

from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket, BracketKind, Unit
from polyweather.domain.settlement import convert_temperature
from polyweather.domain.shadow import (
    ShadowSettlement,
    settled_won,
    shadow_pnl,
    valid_group_outcomes,
)
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=None)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument(
        "--resettle",
        action="store_true",
        help="recompute all decisions in range; also repairs revised labels",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.start is not None and args.start > args.end:
        parser.error("--start must be on or before --end")

    date_filter = "r.target_date <= %s"
    params: list[object] = [args.end]
    if args.start is not None:
        date_filter += " AND r.target_date >= %s"
        params.append(args.start)

    with PostgresStore(args.dsn) as store:
        shadow_rows = store.conn.execute(
            f"""
            SELECT d.decision_id, d.prediction_id, d.run_id, d.decision, d.side,
                   d.fill_shares, d.fill_notional, d.fill_fee
            FROM shadow_decisions d
            JOIN prediction_runs r ON r.run_id = d.run_id
            WHERE (%s OR d.outcome IS NULL) AND {date_filter}
            ORDER BY d.decision_id
            """,
            [args.resettle, *params],
        ).fetchall()

        if not shadow_rows:
            print(f"no unsettled shadow decisions through {args.end}")
            return 0

        run_ids = sorted({int(row[2]) for row in shadow_rows})
        bracket_rows = store.conn.execute(
            """
            WITH latest_labels AS (
                SELECT DISTINCT ON (station_id, date_local, statistic)
                    station_id, date_local, statistic, label_id, value, unit,
                    computed_at
                FROM settlement_labels
                WHERE source IN ('nws_cli', 'metar_routine')
                ORDER BY station_id, date_local, statistic,
                         CASE source WHEN 'nws_cli' THEN 0 ELSE 1 END,
                         computed_at DESC, revision DESC, label_id DESC
            )
            SELECT p.prediction_id, p.run_id, p.station_id, p.statistic,
                   p.event_id, p.bracket_label, p.bracket_kind, p.bracket_low,
                   p.bracket_high, p.bracket_unit, l.label_id, l.value, l.unit,
                   l.computed_at
            FROM bracket_predictions p
            JOIN prediction_runs r ON r.run_id = p.run_id
            JOIN latest_labels l
              ON l.station_id = p.station_id
             AND l.date_local = r.target_date
             AND l.statistic = p.statistic
            WHERE r.run_id = ANY(%s)
            ORDER BY p.run_id, p.station_id, p.statistic, p.bracket_label
            """,
            (run_ids,),
        ).fetchall()

        outcomes_by_group: dict[tuple[int, str, str, str], list[tuple[int, bool]]] = defaultdict(
            list
        )
        units_by_group: dict[tuple[int, str, str, str], set[Unit]] = defaultdict(set)
        label_by_group: dict[
            tuple[int, str, str, str], tuple[int, datetime]
        ] = {}
        converted_units = 0
        for (
            prediction_id,
            run_id,
            station_id,
            statistic,
            event_id,
            bracket_label,
            bracket_kind,
            bracket_low,
            bracket_high,
            bracket_unit,
            label_id,
            label_value,
            label_unit,
            computed_at,
        ) in bracket_rows:
            group_key = (
                int(run_id),
                station_id,
                statistic,
                event_id or f"{station_id}:{statistic}",
            )
            outcomes_by_group.setdefault(group_key, [])
            bracket = Bracket(
                label=bracket_label,
                kind=BracketKind(bracket_kind),
                low=bracket_low,
                high=bracket_high,
                unit=Unit(bracket_unit),
            )
            units_by_group[group_key].add(bracket.unit)
            label_by_group[group_key] = (int(label_id), computed_at)
            label = Decimal(label_value)
            if label_unit != bracket_unit:
                label = convert_temperature(label, Unit(label_unit), bracket.unit)
                converted_units += 1
            outcome = bracket_contains(bracket, label)
            outcomes_by_group[group_key].append((int(prediction_id), outcome))

        valid_outcomes: dict[int, bool] = {}
        valid_label_info: dict[int, tuple[int, datetime]] = {}
        invalid_groups = 0
        for group_key, outcomes in outcomes_by_group.items():
            if len(units_by_group[group_key]) != 1:
                invalid_groups += 1
                continue
            group_outcomes = valid_group_outcomes(outcomes)
            if group_outcomes is None:
                invalid_groups += 1
                continue
            valid_outcomes.update(group_outcomes)
            for prediction_id in group_outcomes:
                valid_label_info[prediction_id] = label_by_group[group_key]

    settlements: list[ShadowSettlement] = []
    skipped_no_outcome = 0
    buys = wins = 0
    notional = fee = pnl = 0.0
    buy_sides: Counter[str] = Counter()
    for (
        decision_id,
        prediction_id,
        _run_id,
        decision,
        side,
        shares,
        fill_notional,
        fill_fee,
    ) in shadow_rows:
        if int(prediction_id) not in valid_outcomes:
            skipped_no_outcome += 1
            continue
        bracket_won = valid_outcomes[int(prediction_id)]
        won = settled_won(bracket_won=bracket_won, side=str(side))
        row_pnl = None
        if decision == "BUY":
            row_pnl = shadow_pnl(
                shares=float(shares),
                notional=float(fill_notional),
                fee=float(fill_fee),
                won=won,
            )
            buys += 1
            buy_sides[str(side)] += 1
            notional += float(fill_notional)
            fee += float(fill_fee)
            pnl += row_pnl
            wins += int(won)
        label_id, label_computed_at = valid_label_info[int(prediction_id)]
        settlements.append(
            ShadowSettlement(
                decision_id=int(decision_id),
                label_id=label_id,
                outcome=won,
                pnl=row_pnl,
                settled_at=label_computed_at,
            )
        )

    if args.dry_run:
        settled = 0
    else:
        with PostgresStore(args.dsn) as store:
            settled = store.settle_shadow_decisions(settlements)
            store.commit()

    wins_text = f"{wins}/{buys}" if buys else "0/0"
    cost = notional + fee
    roi = pnl / cost if cost else 0.0
    print(
        f"shadow_rows={len(shadow_rows)} candidates={len(settlements)} "
        f"settled={settled} skipped_no_outcome={skipped_no_outcome} "
        f"converted_units={converted_units} invalid_groups={invalid_groups} "
        f"buys={buys} buy_sides={dict(sorted(buy_sides.items()))} "
        f"wins={wins_text} notional={notional:.4f} "
        f"fee={fee:.4f} pnl={pnl:.4f} roi={roi:.2%}"
        + (" resettle=1" if args.resettle else "")
        + (" dry_run=1" if args.dry_run else ""),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
