"""Realized against marked equity from finished engine cycles.

*Realized* equity is the bankroll plus the P&L already locked in: cash plus the
cost basis of open positions (``cash + exposure``), so an open position counts at
what was paid for it. *Marked* equity is the cycle's ``equity`` (cash plus open
positions at the best bid), which swings with thin books. Drawdowns are measured
from each series' own running peak.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from polyweather.admin.store import CURVE_MAX_DAYS, CURVE_POINTS, AdminStore, Mode, _f, _utc

_SPLIT_SQL = """
WITH c AS (
    SELECT finished_at, cash + exposure AS realized, equity AS marked
    FROM engine_cycles
    WHERE mode = %(mode)s AND finished_at > started_at AND finished_at >= %(origin)s
), p AS (
    SELECT finished_at, realized, marked,
           max(realized) OVER w AS realized_peak,
           max(marked) OVER w AS marked_peak
    FROM c
    WINDOW w AS (ORDER BY finished_at)
)
SELECT max(finished_at) AS at,
       (array_agg(realized ORDER BY finished_at DESC))[1] AS realized,
       (array_agg(marked ORDER BY finished_at DESC))[1] AS marked,
       min(realized - realized_peak) AS drawdown,
       min(realized / nullif(realized_peak, 0) - 1) AS drawdown_pct,
       min(marked - marked_peak) AS marked_drawdown,
       min(marked / nullif(marked_peak, 0) - 1) AS marked_drawdown_pct
FROM p
GROUP BY date_bin(%(stride)s, finished_at, %(origin)s)
ORDER BY 1
"""

_SERIES = (
    "realized",
    "marked",
    "drawdown",
    "drawdown_pct",
    "marked_drawdown",
    "marked_drawdown_pct",
)


def _min(points: list[dict[str, Any]], key: str) -> float | None:
    values = [point[key] for point in points if point[key] is not None]
    return min(values) if values else None


def equity_split(store: AdminStore, mode: Mode, now: datetime) -> dict[str, Any]:
    """Both equity series downsampled to at most ``CURVE_POINTS`` buckets.

    Each bucket keeps its last value of each series and its deepest drawdown, so
    short troughs survive the downsampling.
    """
    span = store.conn.execute(
        """
        SELECT min(finished_at) AS first, max(finished_at) AS last
        FROM engine_cycles
        WHERE mode = %(mode)s AND finished_at > started_at AND finished_at >= %(since)s
        """,
        {"mode": mode, "since": now - timedelta(days=CURVE_MAX_DAYS)},
    ).fetchone()
    points: list[dict[str, Any]] = []
    if span and span["first"] is not None:
        stride = max((span["last"] - span["first"]) / CURVE_POINTS, timedelta(seconds=1))
        rows = store.conn.execute(
            _SPLIT_SQL,
            {"mode": mode, "origin": span["first"], "stride": stride},
        ).fetchall()
        points = [{"at": _utc(row["at"]), **{key: _f(row[key]) for key in _SERIES}} for row in rows]
    last = points[-1] if points else None
    return {
        "points": points,
        "realized": last["realized"] if last else None,
        "marked": last["marked"] if last else None,
        "max_drawdown": _min(points, "drawdown"),
        "max_drawdown_pct": _min(points, "drawdown_pct"),
        "marked_max_drawdown": _min(points, "marked_drawdown"),
        "marked_max_drawdown_pct": _min(points, "marked_drawdown_pct"),
    }
