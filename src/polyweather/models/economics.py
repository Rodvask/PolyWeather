"""Conservative economic evaluation of a probability ladder against a market.

This is a sensitivity model, not an execution simulator. It buys at most one
YES bracket per event, at the observed market probability plus a fixed spread,
and charges the documented Polymarket taker fee per share.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date


@dataclass(frozen=True, slots=True)
class Trade:
    bracket: str
    model_probability: float
    market_probability: float
    fill: float
    fee: float
    pnl: float
    won: bool

    @property
    def cost(self) -> float:
        return self.fill + self.fee

    @property
    def edge(self) -> float:
        return self.model_probability - self.market_probability

    @property
    def net_edge(self) -> float:
        return self.model_probability - self.cost


def select_trade(
    model_probabilities: dict[str, float],
    market_probabilities: dict[str, float],
    outcome: str,
    *,
    min_edge: float,
    spread: float,
    fee_rate: float,
) -> Trade | None:
    """Return the best positive-EV YES trade, or ``None``.

    The fill is the market probability plus ``spread``, rounded up to a
    one-cent tick. The taker fee follows ``fee_rate * p * (1 - p)`` per share.
    At most one bracket is selected to avoid treating correlated brackets of
    one event as independent trades.
    """
    candidates: list[tuple[float, str, float, float]] = []
    for label in model_probabilities.keys() & market_probabilities.keys():
        market_probability = market_probabilities[label]
        fill = math.ceil((market_probability + spread) * 100.0) / 100.0
        if not 0.0 < fill < 1.0:
            continue
        fee = fee_rate * fill * (1.0 - fill)
        model_probability = model_probabilities[label]
        net_edge = model_probability - fill - fee
        if net_edge < min_edge:
            continue
        candidates.append((net_edge, label, model_probability, fill))
    if not candidates:
        return None
    net_edge, label, model_probability, fill = max(candidates)
    fee = fee_rate * fill * (1.0 - fill)
    won = label == outcome
    return Trade(
        bracket=label,
        model_probability=model_probability,
        market_probability=market_probabilities[label],
        fill=fill,
        fee=fee,
        pnl=(1.0 if won else 0.0) - fill - fee,
        won=won,
    )


@dataclass(frozen=True, slots=True)
class AskFillLevel:
    """One executed ask level in a paper fill."""

    price: float
    shares: float
    notional: float
    fee: float


@dataclass(frozen=True, slots=True)
class PaperFill:
    shares: float
    notional: float
    fee: float
    average_price: float
    levels: int
    fills: tuple[AskFillLevel, ...] = ()

    @property
    def cost(self) -> float:
        return self.notional + self.fee

    @property
    def fee_per_share(self) -> float:
        return self.fee / self.shares if self.shares else 0.0


def paper_fill_asks(
    asks: Iterable[tuple[float, float]],
    *,
    max_shares: float,
    max_price: float,
    fee_rate: float,
    min_order_size: float = 0.0,
) -> PaperFill | None:
    """Walk ask levels, buying at most ``max_shares`` up to ``max_price``.

    Returns ``None`` when the executable size is below ``min_order_size`` or
    there is no ask at or below the limit. Fee is charged per level with the
    documented ``fee_rate * shares * price * (1 - price)``.
    """
    if max_shares <= 0:
        raise ValueError("max_shares must be positive")
    if not 0.0 < max_price <= 1.0:
        raise ValueError("max_price must be in (0, 1]")
    if fee_rate < 0:
        raise ValueError("fee_rate must be non-negative")
    if min_order_size < 0:
        raise ValueError("min_order_size must be non-negative")

    remaining = max_shares
    notional = 0.0
    fee = 0.0
    fills: list[AskFillLevel] = []
    for price, size in sorted(asks):
        if price <= 0.0 or size <= 0.0:
            continue
        if price > max_price:
            break
        take = min(size, remaining)
        if take <= 0.0:
            continue
        remaining -= take
        level_notional = price * take
        level_fee = fee_rate * take * price * (1.0 - price)
        fills.append(
            AskFillLevel(
                price=price,
                shares=take,
                notional=level_notional,
                fee=level_fee,
            ),
        )
        notional += level_notional
        fee += level_fee
        if remaining <= 1e-12:
            break

    shares = max_shares - remaining
    if shares < min_order_size or shares <= 0.0:
        return None
    return PaperFill(
        shares=shares,
        notional=notional,
        fee=fee,
        average_price=notional / shares,
        levels=len(fills),
        fills=tuple(fills),
    )


@dataclass(frozen=True, slots=True)
class WalkForwardSummary:
    days: int
    trades: int
    wins: int
    skipped: int
    final_bankroll: float
    total_pnl: float
    max_drawdown: float
    max_drawdown_fraction: float
    sharpe: float | None
    halted: bool
    halt_reason: str | None


def walk_forward_bankroll(
    rows: Iterable[tuple[date, Trade]],
    *,
    bankroll: float = 1000.0,
    daily_fraction: float = 0.1,
    fill_fraction: float = 1.0,
    max_daily_loss_fraction: float | None = None,
    max_drawdown_fraction: float | None = None,
) -> WalkForwardSummary:
    """Compound selected trades chronologically with a daily capital budget.

    All trades for a target date share that date's budget equally and settle
    together; the next date sees the resulting bankroll. This avoids making the
    result depend on an arbitrary intra-day station order. ``fill_fraction``
    scales the deployed part of each allocation, leaving the remainder in cash
    for a capacity/fill sensitivity. Returns are daily P&L over the
    start-of-day bankroll; Sharpe is annualized with 365 days and is only
    defined with at least 30 traded dates and non-zero variance. Trades with a
    non-positive cost are skipped rather than dividing by zero.

    Loss limits are checked after each settled day; the simulation stops before
    the next date, so it never trades past a breached limit.
    """
    if bankroll <= 0.0:
        raise ValueError("bankroll must be positive")
    if not 0.0 < daily_fraction <= 1.0:
        raise ValueError("daily_fraction must be in (0, 1]")
    if not 0.0 < fill_fraction <= 1.0:
        raise ValueError("fill_fraction must be in (0, 1]")
    if max_daily_loss_fraction is not None and not (
        0.0 < max_daily_loss_fraction <= 1.0
    ):
        raise ValueError("max_daily_loss_fraction must be in (0, 1]")
    if max_drawdown_fraction is not None and not (0.0 < max_drawdown_fraction <= 1.0):
        raise ValueError("max_drawdown_fraction must be in (0, 1]")
    by_date: dict[date, list[Trade]] = defaultdict(list)
    for target_date, trade in rows:
        by_date[target_date].append(trade)

    equity = bankroll
    peak = bankroll
    max_dd = 0.0
    max_dd_fraction = 0.0
    returns: list[float] = []
    days = 0
    trades = 0
    wins = 0
    skipped = 0
    halted = False
    halt_reason: str | None = None
    for target_date in sorted(by_date):
        day_trades = [trade for trade in by_date[target_date] if trade.cost > 0.0]
        skipped += len(by_date[target_date]) - len(day_trades)
        if not day_trades:
            continue
        start = equity
        budget = start * daily_fraction
        per_trade = budget / len(day_trades) * fill_fraction
        pnl = sum((per_trade / trade.cost) * trade.pnl for trade in day_trades)
        equity += pnl
        days += 1
        trades += len(day_trades)
        wins += sum(trade.won for trade in day_trades)
        returns.append(pnl / start)
        if equity > peak:
            peak = equity
        drawdown = peak - equity
        max_dd = max(max_dd, drawdown)
        fraction = drawdown / peak if peak > 0.0 else 0.0
        max_dd_fraction = max(max_dd_fraction, fraction)
        if (
            max_daily_loss_fraction is not None
            and returns[-1] <= -max_daily_loss_fraction
        ):
            halted = True
            halt_reason = "daily_loss_limit"
            break
        if (
            max_drawdown_fraction is not None
            and max_dd_fraction >= max_drawdown_fraction
        ):
            halted = True
            halt_reason = "drawdown_limit"
            break
        if equity <= 0.0:
            halted = True
            halt_reason = "bankrupt"
            break

    sharpe: float | None = None
    if len(returns) >= 30:
        mean = sum(returns) / len(returns)
        variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
        if variance > 0.0:
            sharpe = mean / math.sqrt(variance) * math.sqrt(365.0)
    return WalkForwardSummary(
        days=days,
        trades=trades,
        wins=wins,
        skipped=skipped,
        final_bankroll=equity,
        total_pnl=equity - bankroll,
        max_drawdown=max_dd,
        max_drawdown_fraction=max_dd_fraction,
        sharpe=sharpe,
        halted=halted,
        halt_reason=halt_reason,
    )


def invert_trade(trade: Trade) -> Trade:
    """Flip a settled binary trade to its complementary outcome."""
    won = not trade.won
    pnl = (1.0 if won else 0.0) - trade.cost
    return replace(trade, won=won, pnl=pnl)


@dataclass(frozen=True, slots=True)
class StressRun:
    name: str
    daily_fraction: float
    fill_fraction: float
    summary: WalkForwardSummary


def _fee_shock(trade: Trade, multiplier: float) -> Trade:
    extra_fee = trade.fee * (multiplier - 1.0)
    return replace(trade, fee=trade.fee + extra_fee, pnl=trade.pnl - extra_fee)


def stress_walk_forward(
    rows: Iterable[tuple[date, Trade]],
    *,
    bankroll: float = 1000.0,
    daily_fraction: float = 0.1,
    max_daily_loss_fraction: float | None = None,
    max_drawdown_fraction: float | None = None,
) -> list[StressRun]:
    """Run comparable capital-path perturbations on the selected trades.

    The scenario is deliberately limited to input perturbations: drop the latest
    target date, drop a middle date (API gap), invert every settled outcome,
    increase every fee by 50%, deploy only 70% of each allocation (fill -30%),
    or halve the daily budget. All runs use the same ``walk_forward_bankroll``
    and loss limits.
    """
    rows_list = list(rows)
    dates = sorted({target_date for target_date, _ in rows_list})
    latest = dates[-1] if dates else None
    middle = dates[(len(dates) - 1) // 2] if dates else None
    scenarios: list[tuple[str, float, float, list[tuple[date, Trade]]]] = [
        ("base", daily_fraction, 1.0, rows_list),
        (
            "drop_latest_date",
            daily_fraction,
            1.0,
            [row for row in rows_list if row[0] != latest],
        ),
        (
            "api_gap",
            daily_fraction,
            1.0,
            [row for row in rows_list if row[0] != middle],
        ),
        (
            "invert_outcomes",
            daily_fraction,
            1.0,
            [(target_date, invert_trade(trade)) for target_date, trade in rows_list],
        ),
        (
            "fee_plus_50",
            daily_fraction,
            1.0,
            [(target_date, _fee_shock(trade, 1.5)) for target_date, trade in rows_list],
        ),
        ("fill_minus_30", daily_fraction, 0.7, rows_list),
        ("halve_budget", daily_fraction / 2.0, 1.0, rows_list),
    ]
    return [
        StressRun(
            name=name,
            daily_fraction=fraction,
            fill_fraction=fill,
            summary=walk_forward_bankroll(
                scenario_rows,
                bankroll=bankroll,
                daily_fraction=fraction,
                fill_fraction=fill,
                max_daily_loss_fraction=max_daily_loss_fraction,
                max_drawdown_fraction=max_drawdown_fraction,
            ),
        )
        for name, fraction, fill, scenario_rows in scenarios
    ]


def daily_pnl(rows: Iterable[tuple[date, Trade]]) -> dict[date, float]:
    """Aggregate same-date trades before any cumulative ordering."""
    totals: dict[date, float] = defaultdict(float)
    for target_date, trade in rows:
        totals[target_date] += trade.pnl
    return dict(totals)


def max_drawdown(pnls: Iterable[float]) -> float:
    """Return the peak-to-trough loss of a cumulative P&L sequence.

    Pass one value per day: intra-day trade order is arbitrary when several
    stations settle on the same date and would otherwise change the result.
    """
    cumulative = 0.0
    peak = 0.0
    drawdown = 0.0
    for pnl in pnls:
        cumulative += pnl
        peak = max(peak, cumulative)
        drawdown = max(drawdown, peak - cumulative)
    return drawdown


def cluster_bootstrap_pnl(
    rows: Iterable[tuple[date, Trade]],
    *,
    resamples: int = 2000,
    seed: int = 20261111,
) -> tuple[float, float]:
    """Bootstrap total P&L by target date.

    Brackets on the same date share weather and market conditions, so they are
    resampled as one cluster rather than as independent trades. The interval is
    the central 95% percentile interval.
    """
    if resamples < 1:
        raise ValueError("resamples must be positive")
    by_date: dict[date, list[Trade]] = defaultdict(list)
    for target_date, trade in rows:
        by_date[target_date].append(trade)
    dates = sorted(by_date)
    if not dates:
        return (0.0, 0.0)
    rng = random.Random(seed)
    totals: list[float] = []
    for _ in range(resamples):
        total = 0.0
        for _ in dates:
            total += sum(trade.pnl for trade in by_date[rng.choice(dates)])
        totals.append(total)
    totals.sort()
    return (
        totals[int(0.025 * len(totals))],
        totals[int(0.975 * len(totals)) - 1],
    )


def summarize_trades(trades: Iterable[Trade]) -> dict[str, float | int]:
    rows = list(trades)
    cost = sum(trade.cost for trade in rows)
    pnl = sum(trade.pnl for trade in rows)
    return {
        "trades": len(rows),
        "wins": sum(trade.won for trade in rows),
        "cost": cost,
        "pnl": pnl,
        "roi": pnl / cost if cost else 0.0,
    }
