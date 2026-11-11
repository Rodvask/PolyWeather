#!/usr/bin/env python
"""Report persisted shadow decisions and realized simulated P&L.

Unsettled BUYs carry simulated cost but no realized P&L; ROI uses settled BUYs
only. This script reads the database and never places orders.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import date
from decimal import Decimal

from polyweather.ops.shadow_report import ShadowReportRow, summarize_shadow
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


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
            SELECT d.run_id, r.target_date, d.station_id, d.decision,
                   d.outcome, d.fill_notional, d.fill_fee, d.pnl, d.net_edge
            FROM shadow_decisions d
            JOIN prediction_runs r ON r.run_id = d.run_id
            WHERE {date_filter}
            ORDER BY r.target_date, d.station_id, d.run_id, d.decision_id
            """,
            params,
        ).fetchall()

    report = summarize_shadow(
        ShadowReportRow(
            run_id=int(run_id),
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
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    print(f"shadow over target dates through {args.end}")
    print(_format(report["overall"]))
    for station, summary in report["by_station"].items():
        print(f"  {station:8} {_format(summary)}")
    for target, summary in report["by_target_date"].items():
        print(f"  {target} {_format(summary)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
