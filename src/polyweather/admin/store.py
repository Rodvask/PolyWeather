"""Read-only queries for the trading dashboard.

Only the engine tables (``engine_*``), ``metar_reports`` and ``data_health`` are
read. Every view is scoped to one trading ``mode`` ('paper' or 'live'); the
per-event model state is mode-agnostic and is joined with that mode's positions.
Cycle rows count only once finished (``finished_at > started_at``): the engine
inserts a zero placeholder at cycle start and fills it in at the end.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from typing import Any, Literal

from psycopg import Connection
from psycopg.rows import dict_row

from polyweather.engine.config import EngineConfig

Mode = Literal["paper", "live"]
OrderAction = Literal["BUY", "SELL"]
OrderStatus = Literal["filled", "partial", "unfilled", "rejected", "error"]

CURVE_POINTS = 240
CURVE_MAX_DAYS = 90
DAILY_MAX_DAYS = 90
CYCLE_LIMIT = 60
HISTORY_LIMIT = 500
ORDER_LIMIT_MAX = 2000
METAR_OK_S = 90 * 60
METAR_WARNING_S = 3 * 3600
DEFAULT_MAX_OPEN_TAIL = EngineConfig().max_open_tail
# Model and market disagree when |p - market_p| reaches this many probability points.
DISAGREEMENT_GAP = 0.25
# Entry-probability bucket edges for own-trade calibration; entries below the first
# edge share one extra bucket, and the last bucket includes 1.0.
CALIBRATION_EDGES = (0.80, 0.85, 0.90, 0.95, 1.00)
_EPS = 1e-9
_QUOTE_KEYS = ("yes_bid", "yes_ask", "no_bid", "no_ask")

_CURVE_SQL = """
WITH c AS (
    SELECT finished_at, equity, max(equity) OVER (ORDER BY finished_at) AS peak
    FROM engine_cycles
    WHERE mode = %(mode)s AND finished_at > started_at AND finished_at >= %(origin)s
)
SELECT max(finished_at) AS at,
       (array_agg(equity ORDER BY finished_at DESC))[1] AS equity,
       min(equity - peak) AS drawdown,
       min(equity / nullif(peak, 0) - 1) AS drawdown_pct
FROM c
GROUP BY date_bin(%(stride)s, finished_at, %(origin)s)
ORDER BY 1
"""

# Every position of the mode with the fills that built it, so ROI and entry/exit
# prices survive after ``cost`` drops to zero on close.
_POSITIONS_SQL = """
WITH fills AS (
    SELECT token_id,
           sum(filled_shares) FILTER (WHERE action = 'BUY') AS bought_shares,
           sum(filled_shares * avg_price + fee) FILTER (WHERE action = 'BUY') AS bought_cost,
           sum(filled_shares * avg_price) FILTER (WHERE action = 'BUY') AS bought_notional,
           (array_agg(prob ORDER BY created_at, order_id)
               FILTER (WHERE action = 'BUY'))[1] AS entry_prob,
           (array_agg(reason ORDER BY created_at DESC, order_id DESC)
               FILTER (WHERE action = 'SELL'))[1] AS exit_reason,
           sum(filled_shares) FILTER (WHERE action = 'SELL') AS sold_shares,
           sum(filled_shares * avg_price - fee) FILTER (WHERE action = 'SELL') AS sold_proceeds,
           sum(fee) AS fees
    FROM engine_orders
    WHERE mode = %(mode)s AND filled_shares > 0 AND avg_price IS NOT NULL
    GROUP BY token_id
)
SELECT p.token_id, p.event_id, p.event_slug, p.station_id, p.city, p.target_date,
       p.market_id, p.bracket_label, p.side, p.shares, p.cost, p.realized_pnl,
       p.status, p.opened_at, p.updated_at, p.closed_at, p.mark_bid, p.mark_at,
       p.settle_value, f.bought_shares, f.bought_cost, f.bought_notional, f.entry_prob,
       f.exit_reason, f.sold_shares, f.sold_proceeds, f.fees
FROM engine_positions p
LEFT JOIN fills f ON f.token_id = p.token_id
WHERE p.mode = %(mode)s
ORDER BY p.opened_at DESC, p.token_id
"""

_CYCLE_COLUMNS = """
    cycle_id, started_at, finished_at, events, candidates, orders, halted,
    cash, exposure, mark_value, equity, errors
"""


def _f(value: Any) -> float | None:
    return None if value is None else float(value)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _age(now: datetime, value: datetime | None) -> float | None:
    value = _utc(value)
    if value is None:
        return None
    return (now - value).total_seconds()


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or not denominator:
        return None
    return numerator / denominator


def _day_start(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(UTC).date(), time(), tzinfo=UTC)


def _position(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    shares = _f(row["shares"]) or 0.0
    cost = _f(row["cost"]) or 0.0
    realized = _f(row["realized_pnl"]) or 0.0
    mark_bid = _f(row["mark_bid"])
    bought_shares = _f(row["bought_shares"])
    bought_cost = _f(row["bought_cost"])
    sold_shares = _f(row["sold_shares"])
    is_open = row["status"] == "open"
    mark_value = shares * mark_bid if is_open and mark_bid is not None else None
    unrealized = mark_value - cost if mark_value is not None else None
    invested = bought_cost if bought_cost else (cost if is_open else None)
    exit_price = _ratio(_f(row["sold_proceeds"]), sold_shares)
    if exit_price is None:
        exit_price = _f(row["settle_value"])
    closed_at = _utc(row["closed_at"])
    opened_at = _utc(row["opened_at"])
    return {
        "token_id": row["token_id"],
        "event_id": row["event_id"],
        "event_slug": row["event_slug"],
        "station_id": row["station_id"],
        "city": row["city"],
        "target_date": row["target_date"],
        "market_id": row["market_id"],
        "bracket_label": row["bracket_label"],
        "side": row["side"],
        "status": row["status"],
        "shares": shares,
        "cost": cost,
        "avg_cost": _ratio(cost, shares),
        "entry_price": _ratio(bought_cost, bought_shares) or _ratio(cost, shares),
        "entry_prob": _f(row["entry_prob"]),
        "exit_price": exit_price,
        "invested": invested,
        "mark_bid": mark_bid,
        "mark_at": _utc(row["mark_at"]),
        "mark_value": mark_value,
        "unrealized_pnl": unrealized,
        "unrealized_pct": _ratio(unrealized, cost),
        "realized_pnl": realized,
        "roi": None if is_open else _ratio(realized, invested),
        "fees": _f(row["fees"]) or 0.0,
        "settle_value": _f(row["settle_value"]),
        "exit_reason": _exit_reason(row["exit_reason"]),
        "opened_at": opened_at,
        "closed_at": closed_at,
        "age_s": _age(now, opened_at),
        "hold_s": (closed_at - opened_at).total_seconds() if closed_at and opened_at else None,
    }


def _trade_stats(trades: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate closed/settled positions: one row is one trade."""
    count = wins = losses = 0
    realized = invested = gross_win = gross_loss = 0.0
    rois: list[float] = []
    for trade in trades:
        count += 1
        pnl = trade["realized_pnl"]
        realized += pnl
        if pnl > 0:
            wins += 1
            gross_win += pnl
        elif pnl < 0:
            losses += 1
            gross_loss -= pnl
        if trade["invested"]:
            invested += trade["invested"]
        if trade["roi"] is not None:
            rois.append(trade["roi"])
    return {
        "trades": count,
        "wins": wins,
        "losses": losses,
        "win_rate": wins / count if count else None,
        "realized_pnl": realized,
        "invested": invested,
        "roi": realized / invested if invested else None,
        "avg_roi": sum(rois) / len(rois) if rois else None,
        "profit_factor": gross_win / gross_loss if gross_loss else None,
    }


def _risk_reward(trades: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Size of the average win against the average loss over closed/settled positions."""
    count = 0
    wins: list[float] = []
    losses: list[float] = []
    for trade in trades:
        count += 1
        pnl = trade["realized_pnl"]
        if pnl > 0:
            wins.append(pnl)
        elif pnl < 0:
            losses.append(-pnl)
    gross_win = sum(wins)
    gross_loss = sum(losses)
    return {
        "trades": count,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / count if count else None,
        "gross_win": gross_win,
        "gross_loss": gross_loss,
        "avg_win": gross_win / len(wins) if wins else None,
        "avg_loss": gross_loss / len(losses) if losses else None,
        "profit_factor": gross_win / gross_loss if gross_loss else None,
    }


def _bracket_sort_key(bracket: dict[str, Any]) -> tuple[float, str]:
    lower = _f(bracket.get("lower"))
    return (float("-inf") if lower is None else lower, str(bracket.get("label", "")))


def _mid(bid: float | None, ask: float | None) -> float | None:
    return (bid + ask) / 2 if bid is not None and ask is not None else None


def _market_p(
    yes_bid: float | None,
    yes_ask: float | None,
    no_bid: float | None,
    no_ask: float | None,
) -> float | None:
    """Market-implied YES probability: the YES mid, else one minus the NO mid."""
    yes = _mid(yes_bid, yes_ask)
    if yes is not None:
        return yes
    no = _mid(no_bid, no_ask)
    return None if no is None else 1.0 - no


def _disagrees(gap: float | None) -> bool:
    return gap is not None and abs(gap) >= DISAGREEMENT_GAP - _EPS


def _exit_reason(reason: str | None) -> str | None:
    """The rule that sold a position: ``fair_value: bid=...`` -> ``fair_value``."""
    return reason.split(":", 1)[0].strip() or None if reason else None


def _journal_entry(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    """One position lifecycle (mode, token) that has at least one filled BUY."""
    position = _position(row, now)
    bought_shares = _f(row["bought_shares"])
    realized = position["realized_pnl"]
    if row["status"] == "open":
        exit_route, outcome = "open", "open"
    elif row["status"] == "settled":
        won = (position["settle_value"] or 0.0) > 0
        exit_route, outcome = ("settled_won", "win") if won else ("settled_lost", "loss")
    else:
        exit_route, outcome = "sold", "win" if realized > 0 else "loss"
    return {
        "token_id": row["token_id"],
        "event_slug": row["event_slug"],
        "city": row["city"],
        "target_date": row["target_date"],
        "bracket_label": row["bracket_label"],
        "side": row["side"],
        "status": row["status"],
        "opened_at": position["opened_at"],
        "closed_at": position["closed_at"],
        "hold_s": position["hold_s"],
        "entry_prob": position["entry_prob"],
        "entry_price": _ratio(_f(row["bought_notional"]), bought_shares),
        "shares": bought_shares,
        "invested": position["invested"],
        "fees": position["fees"],
        "exit": exit_route,
        "exit_reason": _exit_reason(row["exit_reason"]) if exit_route == "sold" else None,
        "exit_price": position["exit_price"],
        "outcome": outcome,
        "realized_pnl": realized,
        "unrealized_pnl": position["unrealized_pnl"],
        "roi": position["roi"],
    }


def _calibration_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(trades)
    wins = sum(1 for trade in trades if trade["outcome"] == "win")
    prices = [trade["entry_price"] for trade in trades if trade["entry_price"] is not None]
    return {
        "trades": count,
        "wins": wins,
        "win_rate": wins / count if count else None,
        "avg_p": sum(trade["entry_prob"] for trade in trades) / count if count else None,
        "avg_entry_price": sum(prices) / len(prices) if prices else None,
        "realized_pnl": sum(trade["realized_pnl"] for trade in trades),
    }


def _calibration(entries: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Closed and settled trades bucketed by the model probability at first entry.

    A trade wins when it settled in the money or was sold at a profit.
    """
    closed = [
        entry for entry in entries if entry["outcome"] != "open" and entry["entry_prob"] is not None
    ]
    top = CALIBRATION_EDGES[-1]
    bounds = list(pairwise(CALIBRATION_EDGES))
    if any(entry["entry_prob"] < CALIBRATION_EDGES[0] for entry in closed):
        bounds.insert(0, (0.0, CALIBRATION_EDGES[0]))
    buckets = []
    for lo, hi in bounds:
        members = [
            entry
            for entry in closed
            if lo <= entry["entry_prob"] < hi or (hi == top and entry["entry_prob"] >= hi)
        ]
        buckets.append({"lo": lo, "hi": hi, **_calibration_stats(members)})
    return {"buckets": buckets, "totals": _calibration_stats(closed)}


class AdminStore:
    def __init__(self, conn: Connection[dict[str, Any]]) -> None:
        self.conn = conn
        self.conn.row_factory = dict_row

    def _rows(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return list(self.conn.execute(sql, params).fetchall())

    def _one(self, sql: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    # -- building blocks ---------------------------------------------------

    def account(self, mode: Mode) -> dict[str, Any] | None:
        row = self._one(
            "SELECT mode, bankroll, started_at FROM engine_accounts WHERE mode = %(mode)s",
            {"mode": mode},
        )
        if row is None:
            return None
        return {
            "mode": row["mode"],
            "bankroll": _f(row["bankroll"]),
            "started_at": row["started_at"],
        }

    def position_rows(self, mode: Mode, now: datetime) -> list[dict[str, Any]]:
        return [_position(row, now) for row in self._rows(_POSITIONS_SQL, {"mode": mode})]

    def equity_curve(self, mode: Mode, now: datetime) -> list[dict[str, Any]]:
        """Cycle equity downsampled to at most ``CURVE_POINTS`` buckets.

        Each bucket keeps its last equity and its deepest drawdown from the
        running peak, so short troughs survive the downsampling.
        """
        span = self._one(
            """
            SELECT min(finished_at) AS first, max(finished_at) AS last
            FROM engine_cycles
            WHERE mode = %(mode)s AND finished_at > started_at AND finished_at >= %(since)s
            """,
            {"mode": mode, "since": now - timedelta(days=CURVE_MAX_DAYS)},
        )
        if not span or span["first"] is None:
            return []
        stride = max((span["last"] - span["first"]) / CURVE_POINTS, timedelta(seconds=1))
        rows = self._rows(
            _CURVE_SQL,
            {"mode": mode, "origin": span["first"], "stride": stride},
        )
        return [
            {
                "at": _utc(row["at"]),
                "equity": _f(row["equity"]),
                "drawdown": _f(row["drawdown"]),
                "drawdown_pct": _f(row["drawdown_pct"]),
            }
            for row in rows
        ]

    def last_cycle(self, mode: Mode, now: datetime) -> dict[str, Any] | None:
        row = self._one(
            f"SELECT {_CYCLE_COLUMNS} FROM engine_cycles "
            "WHERE mode = %(mode)s AND finished_at > started_at "
            "ORDER BY started_at DESC LIMIT 1",
            {"mode": mode},
        )
        return self._cycle(row, now) if row else None

    @staticmethod
    def _cycle(row: dict[str, Any], now: datetime) -> dict[str, Any]:
        errors = [str(error) for error in (row["errors"] or [])]
        started = _utc(row["started_at"])
        finished = _utc(row["finished_at"])
        return {
            "cycle_id": row["cycle_id"],
            "started_at": started,
            "finished_at": finished,
            "duration_s": (finished - started).total_seconds() if started and finished else None,
            "age_s": _age(now, finished),
            "events": row["events"],
            "candidates": row["candidates"],
            "orders": row["orders"],
            "halted": bool(row["halted"]),
            "cash": _f(row["cash"]),
            "exposure": _f(row["exposure"]),
            "mark_value": _f(row["mark_value"]),
            "equity": _f(row["equity"]),
            "errors": errors,
        }

    def event_status_counts(self, since: date) -> dict[str, int]:
        rows = self._rows(
            """
            SELECT status, count(*) AS n
            FROM engine_event_state
            WHERE target_date >= %(since)s
            GROUP BY status
            """,
            {"since": since},
        )
        return {str(row["status"]): int(row["n"]) for row in rows}

    # -- views -------------------------------------------------------------

    def summary(self, mode: Mode, now: datetime) -> dict[str, Any]:
        account = self.account(mode)
        bankroll = account["bankroll"] if account else None
        positions = self.position_rows(mode, now)
        open_positions = [p for p in positions if p["status"] == "open"]
        realized_total = sum(p["realized_pnl"] for p in positions)
        exposure = sum(p["cost"] for p in open_positions)
        marked = [p for p in open_positions if p["mark_value"] is not None]
        mark_value = sum(p["mark_value"] for p in marked)
        unrealized = sum(p["unrealized_pnl"] for p in marked)
        unmarked_cost = sum(p["cost"] for p in open_positions if p["mark_value"] is None)
        cash = bankroll + realized_total - exposure if bankroll is not None else None
        # Unmarked positions count at cost so a missing book does not read as a loss.
        equity = cash + mark_value + unmarked_cost if cash is not None else None

        midnight = _day_start(now)
        baseline_row = self._one(
            """
            SELECT equity FROM engine_cycles
            WHERE mode = %(mode)s AND finished_at > started_at AND finished_at < %(midnight)s
            ORDER BY finished_at DESC LIMIT 1
            """,
            {"mode": mode, "midnight": midnight},
        )
        baseline = _f(baseline_row["equity"]) if baseline_row else bankroll
        realized_today = sum(
            p["realized_pnl"]
            for p in positions
            if p["status"] != "open" and p["closed_at"] and p["closed_at"] >= midnight
        )
        orders_today = self._one(
            """
            SELECT count(*) AS orders,
                   count(*) FILTER (WHERE status IN ('filled', 'partial')) AS fills
            FROM engine_orders
            WHERE mode = %(mode)s AND created_at >= %(midnight)s
            """,
            {"mode": mode, "midnight": midnight},
        ) or {"orders": 0, "fills": 0}
        return {
            "mode": mode,
            "now": now,
            "account": account,
            "kpis": {
                "bankroll": bankroll,
                "equity": equity,
                "cash": cash,
                "exposure": exposure,
                "mark_value": mark_value,
                "unrealized_pnl": unrealized,
                "unmarked_positions": len(open_positions) - len(marked),
                "realized_pnl": realized_total,
                "realized_today": realized_today,
                "pnl_today": equity - baseline
                if equity is not None and baseline is not None
                else None,
                "total_pnl": equity - bankroll if equity is not None and bankroll else None,
                "total_return": _ratio(equity - bankroll, bankroll)
                if equity is not None and bankroll
                else None,
                "open_positions": len(open_positions),
                "orders_today": int(orders_today["orders"]),
                "fills_today": int(orders_today["fills"]),
            },
            "last_cycle": self.last_cycle(mode, now),
            "curve": self.equity_curve(mode, now),
            "event_status": self.event_status_counts(midnight.date() - timedelta(days=1)),
        }

    def max_open_tail(self, mode: Mode) -> float:
        """The engine's open-tail gate from the latest cycle config, else its default."""
        row = self._one(
            """
            SELECT config->'max_open_tail' AS value FROM engine_cycles
            WHERE mode = %(mode)s AND finished_at > started_at
            ORDER BY started_at DESC LIMIT 1
            """,
            {"mode": mode},
        )
        value = row["value"] if row else None
        return float(value) if isinstance(value, int | float) else DEFAULT_MAX_OPEN_TAIL

    def events(self, mode: Mode, now: datetime) -> dict[str, Any]:
        """Events from yesterday (UTC) on plus any event we still hold."""
        since = _day_start(now).date() - timedelta(days=1)
        max_open_tail = self.max_open_tail(mode)
        rows = self._rows(
            """
            SELECT event_id, updated_at, event_slug, station_id, icao, city, target_date,
                   unit, local_time, max_so_far, current_temp, last_obs_at, analog_days,
                   open_tail, high_turned, status, brackets
            FROM engine_event_state
            WHERE target_date >= %(since)s
               OR event_id IN (
                   SELECT event_id FROM engine_positions
                   WHERE mode = %(mode)s AND status = 'open'
               )
            ORDER BY city, target_date, event_slug
            """,
            {"since": since, "mode": mode},
        )
        held = self._rows(
            """
            SELECT event_id, market_id, side, shares, cost, mark_bid
            FROM engine_positions
            WHERE mode = %(mode)s AND status = 'open'
            """,
            {"mode": mode},
        )
        by_bracket: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in held:
            shares = _f(row["shares"]) or 0.0
            cost = _f(row["cost"]) or 0.0
            mark_bid = _f(row["mark_bid"])
            by_bracket.setdefault((row["event_id"], row["market_id"]), []).append(
                {
                    "side": row["side"],
                    "shares": shares,
                    "cost": cost,
                    "avg_cost": _ratio(cost, shares),
                    "mark_bid": mark_bid,
                    "unrealized_pnl": shares * mark_bid - cost if mark_bid is not None else None,
                },
            )
        events = []
        for row in rows:
            max_so_far = _f(row["max_so_far"])
            brackets = []
            exposure = 0.0
            disagreement = False
            for raw in sorted(row["brackets"] or [], key=_bracket_sort_key):
                lower = _f(raw.get("lower"))
                upper = _f(raw.get("upper"))
                dead = max_so_far is not None and upper is not None and upper < max_so_far
                holding = by_bracket.get((row["event_id"], str(raw.get("market_id"))), [])
                exposure += sum(position["cost"] for position in holding)
                p = _f(raw.get("p"))
                quotes = {key: _f(raw.get(key)) for key in _QUOTE_KEYS}
                market_p = _market_p(**quotes)
                gap = p - market_p if p is not None and market_p is not None else None
                resolved_yes = raw.get("resolved_yes")
                if not dead and resolved_yes is None and _disagrees(gap):
                    disagreement = True
                brackets.append(
                    {
                        "label": raw.get("label"),
                        "market_id": raw.get("market_id"),
                        "lower": lower,
                        "upper": upper,
                        "p": p,
                        "p_lcb": _f(raw.get("p_lcb")),
                        **quotes,
                        "market_p": market_p,
                        "gap": gap,
                        "resolved_yes": resolved_yes,
                        "dead": dead,
                        "contains_max": max_so_far is not None
                        and not dead
                        and (lower is None or lower <= max_so_far),
                        "positions": holding,
                    },
                )
            # The engine enters only when the day is anchored and its high has turned.
            anchored = (
                row["open_tail"] is not None
                and float(row["open_tail"]) <= max_open_tail
                and row["high_turned"] is True
            )
            events.append(
                {
                    "event_id": row["event_id"],
                    "event_slug": row["event_slug"],
                    "station_id": row["station_id"],
                    "icao": row["icao"],
                    "city": row["city"],
                    "target_date": row["target_date"],
                    "unit": row["unit"],
                    "local_time": row["local_time"],
                    "max_so_far": max_so_far,
                    "current_temp": _f(row["current_temp"]),
                    "last_obs_at": _utc(row["last_obs_at"]),
                    "obs_age_s": _age(now, row["last_obs_at"]),
                    "updated_at": _utc(row["updated_at"]),
                    "updated_age_s": _age(now, row["updated_at"]),
                    "analog_days": row["analog_days"],
                    "open_tail": _f(row["open_tail"]),
                    "high_turned": row["high_turned"],
                    "anchored": anchored,
                    # An open bracket of a tradable (anchored) event is priced far from the model.
                    "disagreement": anchored and row["status"] != "closed" and disagreement,
                    "status": row["status"],
                    "positions": sum(len(b["positions"]) for b in brackets),
                    "exposure": exposure,
                    "brackets": brackets,
                },
            )
        status_counts: dict[str, int] = {}
        for event in events:
            status_counts[event["status"]] = status_counts.get(event["status"], 0) + 1
        return {
            "mode": mode,
            "now": now,
            "since": since,
            "max_open_tail": max_open_tail,
            "disagreement_gap": DISAGREEMENT_GAP,
            "events": events,
            "cities": len({event["city"] for event in events}),
            "status_counts": status_counts,
        }

    def positions(self, mode: Mode, now: datetime) -> dict[str, Any]:
        rows = self.position_rows(mode, now)
        open_rows = sorted(
            (row for row in rows if row["status"] == "open"),
            key=lambda row: (row["target_date"], row["city"], row["bracket_label"]),
        )
        history = sorted(
            (row for row in rows if row["status"] != "open"),
            key=lambda row: row["closed_at"] or row["opened_at"],
            reverse=True,
        )
        marked = [row for row in open_rows if row["unrealized_pnl"] is not None]
        return {
            "mode": mode,
            "now": now,
            "open": open_rows,
            "history": history[:HISTORY_LIMIT],
            "totals": {
                "open_count": len(open_rows),
                "open_cost": sum(row["cost"] for row in open_rows),
                "mark_value": sum(row["mark_value"] for row in marked),
                "unrealized_pnl": sum(row["unrealized_pnl"] for row in marked),
                "closed_count": len(history),
                "realized_pnl": sum(row["realized_pnl"] for row in rows),
                "risk": _risk_reward(history),
            },
        }

    def journal(self, mode: Mode, now: datetime) -> dict[str, Any]:
        """One row per position lifecycle with fills, newest first, and own-trade calibration."""
        entries = [
            _journal_entry(row, now)
            for row in self._rows(_POSITIONS_SQL, {"mode": mode})
            if row["bought_shares"]
        ]
        cities: dict[str, int] = {}
        outcomes = {"open": 0, "win": 0, "loss": 0}
        for entry in entries:
            cities[entry["city"]] = cities.get(entry["city"], 0) + 1
            outcomes[entry["outcome"]] += 1
        return {
            "mode": mode,
            "now": now,
            "trades": entries[:HISTORY_LIMIT],
            "facets": {
                "cities": dict(sorted(cities.items())),
                "outcomes": outcomes,
                "total": len(entries),
            },
            "calibration": _calibration(entries),
        }

    def orders(
        self,
        mode: Mode,
        now: datetime,
        *,
        city: str | None = None,
        action: OrderAction | None = None,
        status: OrderStatus | None = None,
        limit: int = HISTORY_LIMIT,
    ) -> dict[str, Any]:
        params = {"mode": mode, "city": city, "action": action, "status": status, "limit": limit}
        rows = self._rows(
            """
            SELECT order_id, cycle_id, created_at, event_slug, city, target_date,
                   market_id, bracket_label, token_id, side, action, reason, prob,
                   prob_lcb, limit_price, requested_shares, filled_shares, avg_price,
                   fee, status, exchange_order_id, detail
            FROM engine_orders
            WHERE mode = %(mode)s
              AND (%(city)s::text IS NULL OR city = %(city)s)
              AND (%(action)s::text IS NULL OR action = %(action)s)
              AND (%(status)s::text IS NULL OR status = %(status)s)
            ORDER BY created_at DESC, order_id DESC
            LIMIT %(limit)s
            """,
            params,
        )
        facets = self._rows(
            """
            SELECT city, action, status, count(*) AS n
            FROM engine_orders
            WHERE mode = %(mode)s
            GROUP BY city, action, status
            """,
            {"mode": mode},
        )
        cities: dict[str, int] = {}
        actions: dict[str, int] = {}
        statuses: dict[str, int] = {}
        for facet in facets:
            n = int(facet["n"])
            cities[facet["city"]] = cities.get(facet["city"], 0) + n
            actions[facet["action"]] = actions.get(facet["action"], 0) + n
            statuses[facet["status"]] = statuses.get(facet["status"], 0) + n
        orders = []
        for row in rows:
            filled = _f(row["filled_shares"]) or 0.0
            avg_price = _f(row["avg_price"])
            orders.append(
                {
                    "order_id": row["order_id"],
                    "cycle_id": row["cycle_id"],
                    "created_at": _utc(row["created_at"]),
                    "event_slug": row["event_slug"],
                    "city": row["city"],
                    "target_date": row["target_date"],
                    "market_id": row["market_id"],
                    "bracket_label": row["bracket_label"],
                    "token_id": row["token_id"],
                    "side": row["side"],
                    "action": row["action"],
                    "reason": row["reason"],
                    "prob": _f(row["prob"]),
                    "prob_lcb": _f(row["prob_lcb"]),
                    "limit_price": _f(row["limit_price"]),
                    "requested_shares": _f(row["requested_shares"]),
                    "filled_shares": filled,
                    "avg_price": avg_price,
                    "notional": filled * avg_price if avg_price is not None else None,
                    "fee": _f(row["fee"]) or 0.0,
                    "status": row["status"],
                    "exchange_order_id": row["exchange_order_id"],
                    "detail": row["detail"] or {},
                },
            )
        return {
            "mode": mode,
            "now": now,
            "filters": {"city": city, "action": action, "status": status, "limit": limit},
            "orders": orders,
            "facets": {
                "cities": dict(sorted(cities.items())),
                "actions": dict(sorted(actions.items())),
                "statuses": dict(sorted(statuses.items())),
                "total": sum(cities.values()),
            },
        }

    def daily_equity(self, mode: Mode) -> list[dict[str, Any]]:
        return [
            {"day": row["day"], "equity": _f(row["equity"])}
            for row in self._rows(
                """
                SELECT DISTINCT ON ((finished_at AT TIME ZONE 'UTC')::date)
                       (finished_at AT TIME ZONE 'UTC')::date AS day, equity
                FROM engine_cycles
                WHERE mode = %(mode)s AND finished_at > started_at
                ORDER BY (finished_at AT TIME ZONE 'UTC')::date, finished_at DESC
                """,
                {"mode": mode},
            )
        ]

    def performance(self, mode: Mode, now: datetime) -> dict[str, Any]:
        account = self.account(mode)
        bankroll = account["bankroll"] if account else None
        rows = self.position_rows(mode, now)
        trades = [row for row in rows if row["status"] != "open"]
        open_rows = [row for row in rows if row["status"] == "open"]
        curve = self.equity_curve(mode, now)

        daily: dict[date, dict[str, Any]] = {}
        previous = bankroll
        for point in self.daily_equity(mode):
            equity = point["equity"]
            daily[point["day"]] = {
                "day": point["day"],
                "equity": equity,
                "pnl": equity - previous if equity is not None and previous is not None else None,
                "realized_pnl": 0.0,
                "trades": 0,
            }
            previous = equity
        for trade in trades:
            closed = trade["closed_at"]
            if closed is None:
                continue
            day = closed.date()
            bucket = daily.setdefault(
                day,
                {"day": day, "equity": None, "pnl": None, "realized_pnl": 0.0, "trades": 0},
            )
            bucket["realized_pnl"] += trade["realized_pnl"]
            bucket["trades"] += 1
        days = [daily[day] for day in sorted(daily)][-DAILY_MAX_DAYS:]

        def grouped(key: str) -> list[dict[str, Any]]:
            groups: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                groups.setdefault(str(row[key]), []).append(row)
            result = []
            for name, members in groups.items():
                closed = [row for row in members if row["status"] != "open"]
                held = [row for row in members if row["status"] == "open"]
                result.append(
                    {
                        key: name,
                        **_trade_stats(closed),
                        "open": len(held),
                        "unrealized_pnl": sum(row["unrealized_pnl"] or 0.0 for row in held),
                        "fees": sum(row["fees"] for row in members),
                    },
                )
            result.sort(key=lambda item: (-item["realized_pnl"], item[key]))
            return result

        holds = [trade["hold_s"] for trade in trades if trade["hold_s"] is not None]
        realized = [trade["realized_pnl"] for trade in trades]
        last_equity = curve[-1]["equity"] if curve else None
        drawdowns = [point["drawdown"] for point in curve if point["drawdown"] is not None]
        drawdown_pcts = [
            point["drawdown_pct"] for point in curve if point["drawdown_pct"] is not None
        ]
        return {
            "mode": mode,
            "now": now,
            "account": account,
            "totals": {
                **_trade_stats(trades),
                "open": len(open_rows),
                "unrealized_pnl": sum(row["unrealized_pnl"] or 0.0 for row in open_rows),
                "fees": sum(row["fees"] for row in rows),
                "best": max(realized) if realized else None,
                "worst": min(realized) if realized else None,
                "avg_hold_s": sum(holds) / len(holds) if holds else None,
                "max_drawdown": min(drawdowns) if drawdowns else None,
                "max_drawdown_pct": min(drawdown_pcts) if drawdown_pcts else None,
                "equity": last_equity,
                "total_return": _ratio(last_equity - bankroll, bankroll)
                if last_equity is not None and bankroll
                else None,
            },
            "curve": curve,
            "daily": days,
            "by_city": grouped("city"),
            "by_side": grouped("side"),
            "equity_split": self.equity_split(mode, now),
        }

    def equity_split(self, mode: Mode, now: datetime) -> dict[str, Any]:
        from polyweather.admin.equity import equity_split

        return equity_split(self, mode, now)

    def strategy(self, mode: Mode, now: datetime) -> dict[str, Any]:
        from polyweather.admin.strategy import strategy

        return strategy(self, mode, now)

    def metar_freshness(self, now: datetime) -> list[dict[str, Any]]:
        rows = self._rows(
            """
            SELECT s.icao, s.station_id, s.cities, s.engine_obs_at,
                   m.observed_at_utc, m.fetched_at, m.temp_c
            FROM (
                SELECT icao, min(station_id) AS station_id,
                       string_agg(DISTINCT city, ', ') AS cities,
                       max(last_obs_at) AS engine_obs_at
                FROM engine_event_state
                GROUP BY icao
            ) s
            LEFT JOIN LATERAL (
                SELECT observed_at_utc, fetched_at, temp_c
                FROM metar_reports r
                WHERE r.station_icao = s.icao
                ORDER BY observed_at_utc DESC
                LIMIT 1
            ) m ON true
            ORDER BY m.observed_at_utc ASC NULLS FIRST, s.icao
            """,
        )
        result = []
        for row in rows:
            age = _age(now, row["observed_at_utc"])
            if age is None or age > METAR_WARNING_S:
                tone = "critical"
            elif age > METAR_OK_S:
                tone = "warning"
            else:
                tone = "ok"
            result.append(
                {
                    "icao": row["icao"],
                    "station_id": row["station_id"],
                    "cities": row["cities"],
                    "observed_at": _utc(row["observed_at_utc"]),
                    "fetched_at": _utc(row["fetched_at"]),
                    "temp_c": _f(row["temp_c"]),
                    "engine_obs_at": _utc(row["engine_obs_at"]),
                    "age_s": age,
                    "tone": tone,
                },
            )
        return result

    def data_health(self, now: datetime) -> list[dict[str, Any]]:
        return [
            {
                "source": row["source"],
                "status": row["status"],
                "last_ts": _utc(row["last_ts"]),
                "lag_s": row["lag_s"],
                "updated_at": _utc(row["updated_at"]),
                "age_s": _age(now, row["last_ts"]),
            }
            for row in self._rows(
                "SELECT source, status, last_ts, lag_s, updated_at "
                "FROM data_health ORDER BY source",
            )
        ]

    def system(self, mode: Mode, now: datetime) -> dict[str, Any]:
        cycles = [
            self._cycle(row, now)
            for row in self._rows(
                f"SELECT {_CYCLE_COLUMNS} FROM engine_cycles "
                "WHERE mode = %(mode)s AND finished_at > started_at "
                "ORDER BY started_at DESC LIMIT %(limit)s",
                {"mode": mode, "limit": CYCLE_LIMIT},
            )
        ]
        stats = (
            self._one(
                """
            SELECT count(*) AS cycles,
                   avg(extract(epoch FROM finished_at - started_at)) AS avg_duration_s,
                   max(extract(epoch FROM finished_at - started_at)) AS max_duration_s,
                   count(*) FILTER (WHERE jsonb_array_length(errors) > 0) AS error_cycles,
                   count(*) FILTER (WHERE halted) AS halted_cycles,
                   coalesce(sum(orders), 0) AS orders
            FROM engine_cycles
            WHERE mode = %(mode)s AND finished_at > started_at AND started_at >= %(since)s
            """,
                {"mode": mode, "since": now - timedelta(hours=24)},
            )
            or {}
        )
        config = self._one(
            """
            SELECT cycle_id, finished_at, config FROM engine_cycles
            WHERE mode = %(mode)s AND finished_at > started_at
            ORDER BY started_at DESC LIMIT 1
            """,
            {"mode": mode},
        )
        return {
            "mode": mode,
            "now": now,
            "account": self.account(mode),
            "cycles": cycles,
            "stats_24h": {
                "cycles": int(stats.get("cycles") or 0),
                "avg_duration_s": _f(stats.get("avg_duration_s")),
                "max_duration_s": _f(stats.get("max_duration_s")),
                "error_cycles": int(stats.get("error_cycles") or 0),
                "halted_cycles": int(stats.get("halted_cycles") or 0),
                "orders": int(stats.get("orders") or 0),
            },
            "config": config["config"] if config else None,
            "config_cycle_id": config["cycle_id"] if config else None,
            "config_at": _utc(config["finished_at"]) if config else None,
            "event_status": self.event_status_counts(_day_start(now).date() - timedelta(days=1)),
            "metar": self.metar_freshness(now),
            "data_health": self.data_health(now),
        }
