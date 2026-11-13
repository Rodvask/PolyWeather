#!/usr/bin/env python
"""Report persisted shadow decisions and realized simulated P&L.

Unsettled BUYs carry simulated cost but no realized P&L; ROI uses settled BUYs
only. This script reads the database and never places orders. ``--json-out``
persists the same report for the daily cycle.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

from polyweather.ops.shadow_report import ShadowReportRow, summarize_shadow
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _write_report(path: Path, report: dict[str, object]) -> None:
    """Write the report atomically so a crash cannot leave a partial artifact."""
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


def _format(summary: dict[str, object]) -> str:
    decisions = summary["by_decision"]
    return (
        f"decisions={summary['decisions']} settled={summary['settled_decisions']} "
        f"unsettled={summary['unsettled_decisions']} by_decision={decisions} "
        f"buys={summary['buys']} settled_buys={summary['settled_buys']} "
        f"unresolved_buys={summary['unresolved_buys']} wins={summary['wins']} "
        f"win_rate={summary['win_rate']:.4f} cost={summary['cost']:.4f} "
        f"settled_cost={summary['settled_cost']:.4f} fees={summary['fees']:.4f} "
        f"pnl={summary['pnl']:.4f} roi={summary['roi'] * 100:.2f}% "
        f"avg_net_edge={summary['avg_net_edge']:.4f}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=None)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()
    if args.start is not None and args.start > args.end:
        parser.error("--start must be on or before --end")

    date_filter = "r.target_date <= %s"
    params: list[object] = [args.end]
    if args.start is not None:
        date_filter += " AND r.target_date >= %s"
        params.append(args.start)

    with PostgresStore(args.dsn) as store:
        rows = store.conn.execute(
            f"""
            WITH candidates AS (
                SELECT d.decision_id, d.run_id,
                       coalesce((d.config->>'logic_version')::int, 0) AS logic_version,
                       r.target_date, d.station_id,
                       d.decision, d.outcome, d.fill_notional, d.fill_fee,
                       d.pnl, d.net_edge,
                       coalesce(
                           d.event_id,
                           d.station_id || '|' || d.statistic || '|' || r.target_date::text
                       ) AS event_key,
                       CASE
                           WHEN d.settled_at IS NOT NULL
                            AND d.pnl IS NOT NULL
                           THEN 1 ELSE 0
                       END AS realized
                FROM shadow_decisions d
                JOIN prediction_runs r ON r.run_id = d.run_id
                WHERE {date_filter}
            ),
            chosen AS (
                SELECT DISTINCT ON (event_key)
                    *
                FROM candidates
                WHERE decision = 'BUY'
                ORDER BY event_key, realized DESC, decision_id
            )
            SELECT run_id, logic_version, target_date, station_id, decision,
                   outcome, fill_notional, fill_fee, pnl, net_edge
            FROM chosen
            UNION ALL
            SELECT run_id, logic_version, target_date, station_id, decision,
                   outcome, fill_notional, fill_fee, pnl, net_edge
            FROM candidates
            WHERE decision <> 'BUY'
            ORDER BY target_date, station_id, run_id
            """,
            params,
        ).fetchall()

    report = summarize_shadow(
        ShadowReportRow(
            run_id=int(run_id),
            logic_version=int(logic_version),
            target_date=target_date,
            station_id=str(station_id),
            decision=str(decision),
            outcome=outcome,
            fill_notional=Decimal(fill_notional),
            fill_fee=Decimal(fill_fee),
            pnl=Decimal(pnl) if pnl is not None else None,
            net_edge=Decimal(net_edge),
        )
        for (
            run_id,
            logic_version,
            target_date,
            station_id,
            decision,
            outcome,
            fill_notional,
            fill_fee,
            pnl,
            net_edge,
        ) in rows
    )
    report["end"] = args.end.isoformat()
    report["start"] = args.start.isoformat() if args.start is not None else None
    if args.json_out is not None:
        _write_report(args.json_out, report)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    print(f"shadow over target dates through {args.end}")
    print(_format(report["overall"]))
    for version, summary in report["by_logic_version"].items():
        print(f"  logic v{version} {_format(summary)}")
    for station, summary in report["by_station"].items():
        print(f"  {station:8} {_format(summary)}")
    for target, summary in report["by_target_date"].items():
        print(f"  {target} {_format(summary)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
