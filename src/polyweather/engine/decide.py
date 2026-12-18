"""Pure entry/exit decisions for one event ladder.

Each bracket offers two contracts: YES pays 1 if the final high lands in the
bracket, NO pays 1 otherwise. The engine buys a contract only when it is a
near-certainty under the model (``p >= min_prob``) and the price still leaves
``min_edge`` per share after the taker fee against the *conservative*
probability. Held contracts are sold when the market bids at least what the
model says they are worth (fair-value exit) or when the bid reaches the
take-profit price, which recycles capital instead of waiting for resolution.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

YES = "YES"
NO = "NO"
BUY = "BUY"
SELL = "SELL"
_EPS = 1e-9


@dataclass(frozen=True, slots=True)
class Level:
    price: float
    size: float


@dataclass(frozen=True, slots=True)
class Book:
    """Executable side of one outcome token; bids high→low, asks low→high."""

    token_id: str
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]
    tick_size: float
    min_order_size: float

    @property
    def best_bid(self) -> float | None:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return self.asks[0].price if self.asks else None


@dataclass(frozen=True, slots=True)
class Contract:
    """One side of one bracket with the model probability of that side paying."""

    market_id: str
    label: str
    side: str
    token_id: str
    p: float
    p_lcb: float


@dataclass(frozen=True, slots=True)
class Holding:
    token_id: str
    side: str
    market_id: str
    shares: float
    cost: float


@dataclass(frozen=True, slots=True)
class Fill:
    shares: float
    notional: float
    fee: float
    worst_price: float = 0.0

    @property
    def avg_price(self) -> float:
        return self.notional / self.shares if self.shares > 0 else 0.0


@dataclass(frozen=True, slots=True)
class Action:
    action: str
    contract: Contract
    shares: float
    limit_price: float
    expected: Fill
    edge: float
    reason: str


@dataclass(frozen=True, slots=True)
class Policy:
    min_prob: float = 0.80
    min_edge: float = 0.05
    fee_rate: float = 0.01
    kelly_fraction: float = 0.25
    max_order_fraction: float = 0.10
    max_event_fraction: float = 0.10
    max_total_fraction: float = 0.90
    take_profit: float = 0.98
    exit_margin: float = 0.01
    min_notional: float = 1.0
    # Sell when the bid pays the model's value. Off for strategies that do not
    # trust the model's price, which then hold to resolution or take-profit.
    fair_value_exit: bool = True

    def __post_init__(self) -> None:
        for name in ("min_prob", "kelly_fraction", "max_order_fraction",
                     "max_event_fraction", "max_total_fraction", "take_profit"):
            value = getattr(self, name)
            if not 0.0 < value <= 1.0:
                raise ValueError(f"{name} must be in (0, 1]")
        if self.min_edge < 0.0 or self.fee_rate < 0.0 or self.exit_margin < 0.0:
            raise ValueError("min_edge, fee_rate and exit_margin must be non-negative")


@dataclass(frozen=True, slots=True)
class Budget:
    """Capital available to the decision, in USD."""

    equity: float
    cash: float
    total_exposure: float
    event_exposure: float
    allow_entries: bool = True


def fee_per_share(price: float, rate: float) -> float:
    return rate * price * (1.0 - price)


def floor_tick(value: float, tick: float) -> float:
    return round(math.floor(value / tick + _EPS) * tick, 6)


def floor_shares(value: float) -> float:
    return math.floor(value * 100.0 + _EPS) / 100.0


def walk(
    levels: Sequence[Level], shares: float, ok: Callable[[float], bool], fee_rate: float
) -> Fill:
    """Consume ``levels`` in order while ``ok(price)`` holds, up to ``shares``."""
    remaining = shares
    filled = notional = fee = worst = 0.0
    for level in levels:
        if remaining <= _EPS or not ok(level.price):
            break
        take = min(remaining, level.size)
        filled += take
        notional += take * level.price
        fee += take * fee_per_share(level.price, fee_rate)
        worst = level.price
        remaining -= take
    return Fill(shares=round(filled, 2), notional=notional, fee=fee, worst_price=worst)


def entry_limit(contract: Contract, policy: Policy, tick: float) -> float:
    """Highest price that still clears ``min_edge`` against ``p_lcb`` after fees."""
    target = contract.p_lcb - policy.min_edge
    if target <= 0.0:
        return 0.0
    return floor_tick(target - fee_per_share(target, policy.fee_rate), tick)


def _stake_shares(contract: Contract, limit: float, policy: Policy, budget: Budget) -> float:
    unit_cost = limit + fee_per_share(limit, policy.fee_rate)
    if unit_cost >= 1.0 or unit_cost <= 0.0:
        return 0.0
    kelly = max(0.0, (contract.p_lcb - unit_cost) / (1.0 - unit_cost))
    usd = min(
        policy.kelly_fraction * kelly * budget.equity,
        policy.max_order_fraction * budget.equity,
        policy.max_event_fraction * budget.equity - budget.event_exposure,
        policy.max_total_fraction * budget.equity - budget.total_exposure,
        budget.cash,
    )
    return floor_shares(usd / unit_cost) if usd > 0.0 else 0.0


def plan_entry(
    contract: Contract,
    book: Book,
    policy: Policy,
    budget: Budget,
) -> Action | None:
    """Return a BUY that clears every gate, or ``None``."""
    if not budget.allow_entries or contract.p < policy.min_prob:
        return None
    limit = entry_limit(contract, policy, book.tick_size)
    if limit <= 0.0 or book.best_ask is None or book.best_ask > limit:
        return None
    shares = _stake_shares(contract, limit, policy, budget)
    if shares < book.min_order_size:
        return None
    fill = walk(book.asks, shares, lambda price: price <= limit + _EPS, policy.fee_rate)
    if fill.shares < book.min_order_size or fill.notional < policy.min_notional:
        return None
    edge = contract.p_lcb - (fill.notional + fill.fee) / fill.shares
    return Action(
        action=BUY,
        contract=contract,
        shares=fill.shares,
        limit_price=limit,
        expected=fill,
        edge=edge,
        reason=(
            f"p={contract.p:.3f} p_lcb={contract.p_lcb:.3f} "
            f"avg={fill.avg_price:.3f} edge={edge:.3f}"
        ),
    )


def plan_exit(
    holding: Holding,
    contract: Contract,
    book: Book,
    policy: Policy,
) -> Action | None:
    """Sell a held contract when the bid pays at least its model value.

    ``fair_value``: the bid net of fee is at least ``p + exit_margin``, so
    holding is worth less than selling. ``take_profit``: the bid reached the
    take-profit price. Only levels meeting the same test are consumed, and the
    exchange limit is the worst level consumed. A partial sell smaller than the
    exchange minimum or ``min_notional`` waits for more depth instead of
    dribbling the position out in dust; selling the whole holding is always
    allowed.
    """
    if holding.shares < _EPS or book.best_bid is None:
        return None
    if book.best_bid >= policy.take_profit:
        reason = "take_profit"

        def ok(price: float) -> bool:
            return price >= policy.take_profit - _EPS
    elif not policy.fair_value_exit:
        return None
    else:
        reason = "fair_value"
        fair = min(1.0, contract.p + policy.exit_margin)

        def ok(price: float) -> bool:
            return price - fee_per_share(price, policy.fee_rate) >= fair - _EPS

    fill = walk(book.bids, holding.shares, ok, policy.fee_rate)
    if fill.shares < _EPS:
        return None
    partial = fill.shares < holding.shares - _EPS
    if partial and (fill.shares < book.min_order_size or fill.notional < policy.min_notional):
        return None
    return Action(
        action=SELL,
        contract=contract,
        shares=fill.shares,
        limit_price=fill.worst_price,
        expected=fill,
        edge=(fill.notional - fill.fee) / fill.shares - contract.p,
        reason=(
            f"{reason}: bid={book.best_bid:.3f} p={contract.p:.3f} "
            f"avg={fill.avg_price:.3f}"
        ),
    )


def decide_event(
    contracts: Iterable[Contract],
    books: Mapping[str, Book],
    holdings: Mapping[str, Holding],
    policy: Policy,
    budget: Budget,
    *,
    blocked_tokens: frozenset[str] = frozenset(),
) -> list[Action]:
    """Exits for held contracts, then at most one entry for the event.

    ``blocked_tokens`` are tokens the caller will not buy this cycle (for
    example a cooldown after a recent sell). A bracket held on one side is
    never bought on the other side, even when that position is exiting now.
    """
    contracts = list(contracts)
    actions: list[Action] = []
    for contract in contracts:
        holding = holdings.get(contract.token_id)
        book = books.get(contract.token_id)
        if holding is None or book is None:
            continue
        exit_action = plan_exit(holding, contract, book, policy)
        if exit_action is not None:
            actions.append(exit_action)
    exiting = {action.contract.token_id for action in actions}
    held_markets = {
        holding.market_id: holding.side
        for holding in holdings.values()
        if holding.shares > _EPS
    }
    best: Action | None = None
    for contract in contracts:
        if contract.token_id in blocked_tokens or contract.token_id in exiting:
            continue
        held_side = held_markets.get(contract.market_id)
        if held_side is not None and held_side != contract.side:
            continue
        book = books.get(contract.token_id)
        if book is None:
            continue
        candidate = plan_entry(contract, book, policy, budget)
        if candidate is None:
            continue
        if best is None or _roi(candidate) > _roi(best):
            best = candidate
    if best is not None:
        actions.append(best)
    return actions


def _roi(action: Action) -> float:
    unit = (action.expected.notional + action.expected.fee) / action.expected.shares
    return action.edge / unit
