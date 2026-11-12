"""Conservative economic evaluation of a probability ladder against a market.

This is a sensitivity model, not an execution simulator. It buys at most one
YES bracket per event, at the observed market probability plus a fixed spread,
and charges the documented Polymarket taker fee per share.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass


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
