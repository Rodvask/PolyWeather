"""Aggregate persisted shadow decisions into an operational performance report.

The report intentionally separates all BUY costs from settled BUY costs: an
unsettled position has a real simulated cost but no realized P&L yet. ROI is
therefore computed only over settled BUYs.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path


def shadow_report_path(target_date: date, root: Path) -> Path:
    """Return the canonical daily shadow report artifact path."""
    return root / "artifacts" / "shadow" / f"report-{target_date.isoformat()}.json"


@dataclass(frozen=True, slots=True)
class ShadowReportRow:
    run_id: int
    logic_version: int
    target_date: date
    station_id: str
    decision: str
    outcome: bool | None
    fill_notional: Decimal
    fill_fee: Decimal
    pnl: Decimal | None
    net_edge: Decimal


def _summary(rows: list[ShadowReportRow]) -> dict[str, object]:
    by_decision: dict[str, int] = {}
    for row in rows:
        by_decision[row.decision] = by_decision.get(row.decision, 0) + 1

    buys = [row for row in rows if row.decision == "BUY"]
    settled_buys = [row for row in buys if row.outcome is not None]
    all_cost = sum((row.fill_notional + row.fill_fee for row in buys), Decimal(0))
    settled_cost = sum(
        (row.fill_notional + row.fill_fee for row in settled_buys),
        Decimal(0),
    )
    fees = sum((row.fill_fee for row in buys), Decimal(0))
    pnl = sum((row.pnl or Decimal(0) for row in settled_buys), Decimal(0))
    wins = sum(1 for row in settled_buys if row.outcome)
    avg_net_edge = (
        sum((row.net_edge for row in buys), Decimal(0)) / len(buys) if buys else Decimal(0)
    )
    return {
        "decisions": len(rows),
        "settled_decisions": sum(1 for row in rows if row.outcome is not None),
        "unsettled_decisions": sum(1 for row in rows if row.outcome is None),
        "by_decision": dict(sorted(by_decision.items())),
        "buys": len(buys),
        "settled_buys": len(settled_buys),
        "unresolved_buys": len(buys) - len(settled_buys),
        "wins": wins,
        "win_rate": float(wins / len(settled_buys)) if settled_buys else 0.0,
        "cost": float(all_cost),
        "settled_cost": float(settled_cost),
        "fees": float(fees),
        "pnl": float(pnl),
        "roi": float(pnl / settled_cost) if settled_cost else 0.0,
        "avg_net_edge": float(avg_net_edge),
    }


def summarize_shadow(rows: Iterable[ShadowReportRow]) -> dict[str, object]:
    """Return pooled, per-station, and per-target-date summaries."""
    row_list = list(rows)
    by_station: dict[str, list[ShadowReportRow]] = defaultdict(list)
    by_date: dict[str, list[ShadowReportRow]] = defaultdict(list)
    by_logic: dict[str, list[ShadowReportRow]] = defaultdict(list)
    for row in row_list:
        by_station[row.station_id].append(row)
        by_date[row.target_date.isoformat()].append(row)
        by_logic[str(row.logic_version)].append(row)
    return {
        "overall": _summary(row_list),
        "by_logic_version": {
            version: _summary(group)
            for version, group in sorted(by_logic.items(), key=lambda item: int(item[0]))
        },
        "by_station": {station: _summary(group) for station, group in sorted(by_station.items())},
        "by_target_date": {target: _summary(group) for target, group in sorted(by_date.items())},
    }
