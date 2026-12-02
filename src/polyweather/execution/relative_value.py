"""Conservative economics for relative-value ``YES_k + NO_j`` pairs.

The pair pays 2 if ``k`` settles, 0 if ``j`` settles, and 1 otherwise. It is a
long-``k``/short-``j`` relative bet, not a hedge. This module contains only
pure math; it never builds an order or reads the database.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

ONE = Decimal(1)


@dataclass(frozen=True, slots=True)
class RelativeValue:
    """Conservative payoff, cost, fee and net edge per share."""

    value_lcb: Decimal
    cost: Decimal
    fee: Decimal
    edge: Decimal


def _probability(value: Decimal, name: str) -> Decimal:
    if not Decimal(0) <= value <= ONE:
        raise ValueError(f"{name} must be in [0, 1]")
    return value


def _price(value: Decimal, name: str) -> Decimal:
    if not Decimal(0) <= value <= ONE:
        raise ValueError(f"{name} must be in [0, 1]")
    return value


def relative_value_edge(
    *,
    probability_lcb_k: Decimal,
    probability_ucb_j: Decimal,
    yes_ask_k: Decimal,
    yes_bid_j: Decimal,
    fee_rate: Decimal,
) -> RelativeValue:
    """Return the conservative edge of buying ``YES_k`` and ``NO_j``.

    ``NO_j`` is bought at the complement of the YES bid, so its ask is
    ``1 - yes_bid_j``. The conservative payoff uses ``p_lcb_k`` and
    ``p_ucb_j``; using ``p_lcb_j`` for the short leg would overstate the edge.
    Both legs are charged the taker fee at their execution price.
    """
    _probability(probability_lcb_k, "probability_lcb_k")
    _probability(probability_ucb_j, "probability_ucb_j")
    _price(yes_ask_k, "yes_ask_k")
    _price(yes_bid_j, "yes_bid_j")
    if not Decimal(0) <= fee_rate < ONE:
        raise ValueError("fee_rate must be in [0, 1)")

    no_ask = ONE - yes_bid_j
    value_lcb = ONE + probability_lcb_k - probability_ucb_j
    cost = yes_ask_k + no_ask
    fee = fee_rate * (
        yes_ask_k * (ONE - yes_ask_k) + no_ask * (ONE - no_ask)
    )
    return RelativeValue(
        value_lcb=value_lcb,
        cost=cost,
        fee=fee,
        edge=value_lcb - cost - fee,
    )


def no_ask_ladder_from_yes_bids(
    bids: Iterable[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Mirror a YES bid ladder into the executable NO ask ladder.

    A YES bid at price ``b`` is the counterparty of a NO ask at ``1 - b`` with
    the same size, which is the same contract ``relative_value_edge`` prices.
    A NO buy therefore walks this ladder exactly like a YES buy walks the ask
    side of the stored book, and the taker fee of the NO token is charged at the
    mirrored price. Levels outside ``(0, 1)`` and non-positive sizes are
    dropped; an empty result means the book had no usable bid and the NO side
    must not be priced.

    Prices use floats here because the paper fill path (``paper_fill_asks``)
    does; the mirrored price is rounded to ten decimals so the complement of a
    stored tick lands back on the tick grid.
    """
    ladder = [
        (round(1.0 - float(price), 10), float(size))
        for price, size in bids
        if 0.0 < float(price) < 1.0 and float(size) > 0.0
    ]
    return sorted(ladder)


def pair_capacity(
    *,
    yes_ask_size_k: Decimal,
    yes_bid_size_j: Decimal,
) -> Decimal:
    """Return the shares executable on both legs of the pair.

    The YES leg consumes the ask size of ``k`` and the NO leg consumes the YES
    bid size of ``j`` (the NO ask mirrors that bid).
    """
    if yes_ask_size_k < 0:
        raise ValueError("yes_ask_size_k must be non-negative")
    if yes_bid_size_j < 0:
        raise ValueError("yes_bid_size_j must be non-negative")
    return min(yes_ask_size_k, yes_bid_size_j)
