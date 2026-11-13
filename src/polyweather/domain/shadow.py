"""Paper shadow decisions and settlement values.

A shadow decision records an executable paper fill, not an order. Only the
selected ``BUY`` row carries P&L; ``NO_EDGE`` and ``DUPLICATE_EVENT`` rows
remain as counterfactuals. Settlement is separate from the decision so a
decision can be persisted before the official label exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class ShadowDecision:
    run_id: int
    prediction_id: int
    config_hash: str
    config: dict[str, Any]
    event_id: str | None
    station_id: str
    statistic: str
    market_id: str
    yes_token: str | None
    bracket_label: str
    probability: float
    probability_lcb: float
    book_observed_at: datetime
    best_ask: float | None
    fill_shares: float
    fill_average_price: float
    fill_notional: float
    fill_fee: float
    fee_per_share: float
    net_edge: float
    decision: str


@dataclass(frozen=True, slots=True)
class ShadowSettlement:
    decision_id: int
    label_id: int
    outcome: bool
    pnl: float | None
    settled_at: datetime


@dataclass(frozen=True, slots=True)
class ShadowPosition:
    """One unresolved paper BUY at its original cost basis."""

    target_date: date
    station_id: str
    statistic: str
    event_id: str | None
    notional: float


@dataclass(frozen=True, slots=True)
class ShadowPnl:
    """One settled paper BUY and its realized P&L."""

    settled_at: datetime
    pnl: float


def shadow_pnl(
    *,
    shares: float,
    notional: float,
    fee: float,
    won: bool,
) -> float:
    """P&L for a fully filled binary YES position."""
    payout = shares if won else 0.0
    return payout - notional - fee


def valid_group_outcomes(
    outcomes: list[tuple[int, bool]],
) -> dict[int, bool] | None:
    """Return outcomes only when exactly one bracket in the ladder wins.

    Settlement labels must identify one and only one bracket per event/run.
    Zero winners (label outside the ladder) or multiple winners (overlapping
    brackets) are ambiguous and must not be turned into P&L.
    """
    if sum(1 for _, won in outcomes if won) != 1:
        return None
    return dict(outcomes)
