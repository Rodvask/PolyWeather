"""Consensus entries: back the market's favourite only when the model agrees.

The edge strategy bets the model against the market and lost: the market is
the better forecaster (see :mod:`polyweather.engine.skill`). Consensus never
bets against the market. It buys a contract the market already prices as a
strong favourite (``min_market``) when the model independently calls it
near-certain (``min_model``) and the ask still leaves room (``max_price``).

On Dec 9-13 resolved predictions, priced at the recorded asks and held to
resolution, the first such entry per event won 37 of 38 times at an average
cost of 0.89, about +8.9% per dollar staked; with the model threshold at 0.90
instead of 0.95 the same rule lost money. That is four days in-sample, so
consensus runs in paper until its own fills say otherwise.

Dec 14-17 paper fills showed that the empirical model is badly overconfident:
its raw probabilities above 0.95 won only about 80% of the time, while the
market tracked the outcome. The default entry gate now requires a 0.93 market
probability and the model's conservative 90% lower bound (p_lcb) at 0.95,
not its raw point estimate. Stake stays at 3% of equity and total open
exposure at 30% so a cluster of simultaneous losses is bounded.

One entry per event at a fixed ``stake`` fraction of equity; positions are
held to resolution (or the take-profit bid), not sold on the model's value.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from polyweather.engine.decide import (
    _EPS,
    BUY,
    YES,
    Action,
    Book,
    Budget,
    Contract,
    Level,
    Policy,
    fee_per_share,
    floor_shares,
    walk,
)
from polyweather.engine.skill import MAX_SPREAD, market_probability


@dataclass(frozen=True, slots=True)
class ConsensusRule:
    min_market: float = 0.93
    min_model: float = 0.95
    max_price: float = 0.95
    stake: float = 0.03
    max_exposure: float = 0.30

    def __post_init__(self) -> None:
        for name in ("min_market", "min_model", "max_price", "stake", "max_exposure"):
            value = getattr(self, name)
            if not 0.0 < value <= 1.0:
                raise ValueError(f"{name} must be in (0, 1]")


def side_market_probability(
    contract: Contract, books: Mapping[str, Book], yes_token: str, no_token: str
) -> float | None:
    """Market-implied probability that ``contract`` pays, from both books."""
    yes, no = books.get(yes_token), books.get(no_token)
    p_yes = market_probability(
        yes.best_bid if yes else None,
        yes.best_ask if yes else None,
        no.best_bid if no else None,
        no.best_ask if no else None,
        max_spread=MAX_SPREAD,
    )
    if p_yes is None:
        return None
    return p_yes if contract.side == YES else 1.0 - p_yes


def _affordable_shares(
    levels: Sequence[Level], usd: float, max_price: float, fee_rate: float
) -> float:
    """Largest share count within ``usd``, priced at the levels actually taken."""
    remaining = usd
    shares = 0.0
    for level in levels:
        if remaining <= _EPS or level.price > max_price + _EPS:
            break
        unit = level.price + fee_per_share(level.price, fee_rate)
        take = min(level.size, remaining / unit)
        shares += take
        remaining -= take * unit
        if take < level.size - _EPS:
            break
    return floor_shares(shares)


def plan_consensus_entry(
    contracts: Iterable[tuple[Contract, float | None]],
    books: Mapping[str, Book],
    policy: Policy,
    budget: Budget,
    rule: ConsensusRule,
) -> Action | None:
    """The best consensus BUY for one event, or ``None``.

    ``contracts`` pairs each contract with its market-implied probability.
    Only an event without exposure is entered.
    """
    if not budget.allow_entries or budget.event_exposure > _EPS:
        return None
    best: Action | None = None
    for contract, market_p in contracts:
        if (
            market_p is None
            or market_p < rule.min_market
            or contract.p < rule.min_model
            or contract.p_lcb < rule.min_model
        ):
            continue
        book = books.get(contract.token_id)
        if book is None or book.best_ask is None or book.best_ask > rule.max_price + _EPS:
            continue
        total_cap = min(policy.max_total_fraction, rule.max_exposure) * budget.equity
        cap_usd = min(
            policy.max_event_fraction * budget.equity - budget.event_exposure,
            total_cap - budget.total_exposure,
            budget.cash,
        )
        usd = min(rule.stake * budget.equity, cap_usd)
        if usd <= 0.0:
            continue
        # Size at the ask levels actually consumed, not at the max_price cap:
        # a cheaper contract can clear the exchange minimum with the same USD.
        shares = _affordable_shares(book.asks, usd, rule.max_price, policy.fee_rate)
        if shares < book.min_order_size:
            # A small account can still buy the exchange minimum when the
            # event cap has room above the nominal stake.
            if cap_usd <= usd + _EPS:
                continue
            needed = walk(
                book.asks,
                book.min_order_size,
                lambda price: price <= rule.max_price + _EPS,
                policy.fee_rate,
            )
            if (
                needed.shares < book.min_order_size
                or needed.notional + needed.fee > cap_usd + _EPS
            ):
                continue
            shares = needed.shares
        fill = walk(
            book.asks, shares, lambda price: price <= rule.max_price + _EPS, policy.fee_rate
        )
        if fill.shares < book.min_order_size or fill.notional < policy.min_notional:
            continue
        cost = (fill.notional + fill.fee) / fill.shares
        edge = min(contract.p_lcb, market_p) - cost
        action = Action(
            action=BUY,
            contract=contract,
            shares=fill.shares,
            limit_price=fill.worst_price,
            expected=fill,
            edge=edge,
            reason=(
                f"consensus: p={contract.p:.3f} lcb={contract.p_lcb:.3f} "
                f"market={market_p:.3f} avg={fill.avg_price:.3f}"
            ),
        )
        if best is None or contract.p_lcb - cost > best.contract.p_lcb - (
            (best.expected.notional + best.expected.fee) / best.expected.shares
        ):
            best = action
    return best


@dataclass(frozen=True, slots=True)
class ConsensusBrake:
    """Stop consensus entries once its own results contradict the backtest.

    The backtest lost one event in 38; a loss costs about ten wins. Entries
    pause when ``max_losses`` of the last ``recent`` finished positions lost,
    or when cumulative P&L falls ``drawdown`` (a fraction of the bankroll)
    below its peak. A single loss among many small wins is the expected
    pattern, so the brake looks at money lost rather than at a short window's
    sign. Only positions closed after ``reset_at`` count, so a review can
    restart the count; until then a tripped brake stays on.
    """

    max_losses: int = 3
    recent: int = 10
    drawdown: float = 0.15

    def __post_init__(self) -> None:
        if self.max_losses < 0 or self.recent < 1:
            raise ValueError("brake sizes must be positive (max_losses 0 disables)")
        if not 0.0 < self.drawdown <= 1.0:
            raise ValueError("drawdown must be in (0, 1]")

    @property
    def enabled(self) -> bool:
        return self.max_losses > 0

    def reason(self, pnls: Sequence[float], bankroll: float) -> str | None:
        """Why entries stop, given realized P&L most recent first, or ``None``."""
        if not self.enabled:
            return None
        recent = pnls[: self.recent]
        losses = sum(1 for pnl in recent if pnl < 0)
        if losses >= self.max_losses:
            return f"{losses} losses in the last {len(recent)} consensus positions"
        total = peak = 0.0
        for pnl in reversed(pnls):
            total += pnl
            peak = max(peak, total)
        if peak - total >= self.drawdown * bankroll - 1e-9:
            return (
                f"consensus P&L {total:+.2f} USD is {peak - total:.2f} below its peak "
                f"{peak:+.2f} (limit {self.drawdown * bankroll:.2f})"
            )
        return None
