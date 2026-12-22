#!/usr/bin/env python
"""How would the consensus rule have done on every bracket, and how did it do?

Replay: every resolved prediction recorded with its asks (``yes_ask``,
``no_ask``; migration 0041) and the model's bounds (``p_lcb``, ``p_ucb``;
migration 0043) is a candidate on both sides. A side qualifies when the market
gives it at least ``--min-market``, the model's conservative lower bound is at
least ``--min-model`` and its ask is at most ``--max-price``. As the engine
does, only the first qualifying side of each event is bought (the widest margin
of bound over cost within a slot), at its ask plus the taker fee; the replay
holds it to resolution. Older predictions lack the bounds and are left out.
The grid below repeats the replay over nearby thresholds: a rule worth trading
stays positive around its setting.

Forecast: log loss (lower is better) of the station-history analogs, the
ensemble forecast, their blend and the market, over the same resolved
predictions that blended a forecast.

Fills: the engine's own consensus positions (BUY reason ``consensus:``) by
status, with realized P&L of the finished ones.

Example:
    .venv/bin/python scripts/consensus_report.py --days 14
"""

from __future__ import annotations

import argparse
import os
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import psycopg

from polyweather.engine.decide import fee_per_share
from polyweather.engine.skill import log_loss
from polyweather.storage import default_dsn

FEE_RATE = 0.01


def configured_rule(env: Mapping[str, str] | None = None) -> tuple[float, float, float]:
    """``(min_market, min_model, max_price)`` from the active engine settings."""
    source = os.environ if env is None else env

    def value(name: str, default: float) -> float:
        raw = source.get(name, "").strip()
        return float(raw) if raw else default

    return (
        value("ENGINE_CONSENSUS_MIN_MARKET", 0.93),
        value("ENGINE_CONSENSUS_MIN_MODEL", 0.95),
        value("ENGINE_CONSENSUS_MAX_PRICE", 0.95),
    )


@dataclass(frozen=True, slots=True)
class Candidate:
    event_id: str
    target_date: date
    slot: datetime
    p_lcb: float
    market: float
    cost: float
    ask: float
    won: bool


def candidates(rows) -> list[Candidate]:
    """Both sides of each resolved prediction that has bounds and an ask."""
    out: list[Candidate] = []
    for event_id, target_date, slot, p_lcb, p_ucb, market_p, yes_ask, no_ask, outcome in rows:
        if p_lcb is None or p_ucb is None:
            continue
        for bound, market, ask, won in (
            (p_lcb, market_p, yes_ask, outcome),
            (1.0 - p_ucb, 1.0 - market_p, no_ask, not outcome),
        ):
            if ask is None or ask <= 0.0 or ask >= 1.0:
                continue
            cost = ask + fee_per_share(ask, FEE_RATE)
            out.append(Candidate(event_id, target_date, slot, bound, market, cost, ask, won))
    return out


@dataclass(frozen=True, slots=True)
class Result:
    events: int
    losses: int
    staked: float
    pnl: float
    by_day: dict[date, float]

    @property
    def roi(self) -> float:
        return self.pnl / self.staked if self.staked else 0.0


def replay(
    items: list[Candidate], *, min_market: float, min_model: float, max_price: float
) -> Result:
    first: dict[str, Candidate] = {}
    for item in sorted(items, key=lambda c: (c.slot, c.cost - c.p_lcb)):
        if (
            item.market >= min_market
            and item.p_lcb >= min_model
            and item.ask <= max_price + 1e-9
        ):
            first.setdefault(item.event_id, item)
    by_day: dict[date, float] = defaultdict(float)
    for item in first.values():
        by_day[item.target_date] += (1.0 if item.won else 0.0) - item.cost
    return Result(
        events=len(first),
        losses=sum(1 for item in first.values() if not item.won),
        staked=sum(item.cost for item in first.values()),
        pnl=sum(by_day.values()),
        by_day=dict(sorted(by_day.items())),
    )


def forecast_scores(rows) -> dict[str, float]:
    """Mean log loss per source over ``(analog, forecast, blend, market, outcome)`` rows."""
    return {
        name: sum(log_loss(row[index], row[4]) for row in rows) / len(rows)
        for index, name in enumerate(("analog", "forecast", "blend", "market"))
    }


def _line(label: str, result: Result) -> str:
    return (
        f"{label:34} events={result.events:4d} lost={result.losses:3d} "
        f"pnl/share={result.pnl / result.events if result.events else 0.0:+.3f} "
        f"roi={result.roi:+6.1%}"
    )


def report(conn: psycopg.Connection, since: datetime, args: argparse.Namespace) -> None:
    rows = conn.execute(
        """
        SELECT event_id, target_date, slot, p_lcb, p_ucb, market_p, yes_ask, no_ask, outcome
        FROM engine_predictions
        WHERE outcome IS NOT NULL AND slot >= %s
          AND (yes_ask IS NOT NULL OR no_ask IS NOT NULL)
        """,
        (since,),
    ).fetchall()
    items = candidates(rows)
    bounded = sum(1 for row in rows if row[3] is not None and row[4] is not None)
    print(
        f"## Replay on {bounded} resolved predictions with asks and bounds "
        f"({len(rows) - bounded} without bounds left out)"
    )
    main = replay(items, min_market=args.min_market, min_model=args.min_model,
                  max_price=args.max_price)
    print(_line(f"market>={args.min_market} model>={args.min_model} ask<={args.max_price}", main))
    for day, pnl in main.by_day.items():
        print(f"  {day}  {pnl:+.3f} per share")
    print("\n## Nearby thresholds")
    for min_market in (args.min_market - 0.05, args.min_market, args.min_market + 0.03):
        for min_model in (0.90, 0.93, 0.95, 0.97):
            for max_price in (args.max_price - 0.02, args.max_price, args.max_price + 0.02):
                result = replay(items, min_market=min_market, min_model=min_model,
                                max_price=max_price)
                print(_line(f"market>={min_market:.2f} model>={min_model:.2f} "
                            f"ask<={max_price:.2f}", result))

    print("\n## Forecast log loss")
    scored = conn.execute(
        """
        SELECT analog_p, forecast_p, p, market_p, outcome, tradable, event_id
        FROM engine_predictions
        WHERE outcome IS NOT NULL AND slot >= %s AND forecast_p IS NOT NULL
        """,
        (since,),
    ).fetchall()
    for label, subset in (("all", scored), ("tradable", [row for row in scored if row[5]])):
        if not subset:
            print(f"  {label:8} none")
            continue
        losses = " ".join(f"{k}={v:.4f}" for k, v in forecast_scores(subset).items())
        print(f"  {label:8} n={len(subset)} events={len({row[6] for row in subset})} {losses}")

    print("\n## Engine fills")
    fills = conn.execute(
        """
        SELECT p.status, count(*), sum(p.realized_pnl),
               count(*) FILTER (WHERE p.realized_pnl < 0)
        FROM engine_positions p
        WHERE p.mode = %s AND p.opened_at >= %s AND EXISTS (
            SELECT 1 FROM engine_orders o
            WHERE o.mode = p.mode AND o.token_id = p.token_id AND o.action = 'BUY'
              AND o.filled_shares > 0 AND o.reason LIKE 'consensus:%%')
        GROUP BY p.status ORDER BY p.status
        """,
        (args.mode, since),
    ).fetchall()
    if not fills:
        print("  none")
    for status, count, pnl, losses in fills:
        detail = "" if status == "open" else f" realized={float(pnl):+.2f} USD losses={losses}"
        print(f"  {status:8} {count:4d}{detail}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=default_dsn())
    parser.add_argument("--days", type=float, default=14.0)
    parser.add_argument("--mode", default="paper")
    min_market, min_model, max_price = configured_rule()
    parser.add_argument("--min-market", type=float, default=min_market)
    parser.add_argument("--min-model", type=float, default=min_model)
    parser.add_argument("--max-price", type=float, default=max_price)
    args = parser.parse_args()
    since = datetime.now(UTC) - timedelta(days=args.days)
    with psycopg.connect(args.dsn, autocommit=True) as conn:
        report(conn, since, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
