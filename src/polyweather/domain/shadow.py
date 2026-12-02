"""Paper shadow decisions and settlement values.

A shadow decision records an executable paper fill, not an order. It names the
traded ``side``: ``YES`` pays when the bracket settles, ``NO`` pays when it does
not. Only the selected ``BUY`` row carries P&L; ``NO_EDGE`` and
``DUPLICATE_EVENT`` rows remain as counterfactuals. Settlement is separate from
the decision so a decision can be persisted before the official label exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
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
    drift_multiplier: float | None = None
    drift_reason: str | None = None
    side: str = "YES"


@dataclass(frozen=True, slots=True)
class ShadowSettlement:
    decision_id: int
    label_id: int
    outcome: bool
    pnl: float | None
    settled_at: datetime


@dataclass(frozen=True, slots=True)
class ShadowPosition:
    """One unresolved paper BUY at its original cost basis.

    ``mark_bid`` is the latest stored quote at or before the portfolio cutoff;
    it is an indicative liquidation mark, not a fill. For a YES position it is
    the YES best bid; for a NO position it is the mirror of the YES best ask
    (``1 - ask``), which is the same complement contract the NO entry uses, not
    a stored NO book. A missing quote is left as ``None`` and must never be
    treated as zero.
    """

    target_date: date
    station_id: str
    statistic: str
    event_id: str | None
    notional: float
    decision_id: int | None = None
    token_id: str | None = None
    shares: float = 0.0
    fee: float = 0.0
    mark_bid: float | None = None
    mark_observed_at: datetime | None = None

    @property
    def marked_value(self) -> float | None:
        """Return best-bid liquidation value, or ``None`` without a bid."""
        if self.mark_bid is None:
            return None
        return self.shares * self.mark_bid

    @property
    def unrealized_pnl(self) -> float | None:
        """Return value net of entry cost and entry fee, or ``None``."""
        value = self.marked_value
        if value is None:
            return None
        return value - self.notional - self.fee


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
    """P&L for a fully filled binary position (YES or NO)."""
    payout = shares if won else 0.0
    return payout - notional - fee


def settled_won(*, bracket_won: bool, side: str = "YES") -> bool:
    """Return whether a bought side wins when its bracket settles.

    A YES buy pays when the bracket wins; a NO buy pays when it does not, so
    settlement must read the recorded side before computing P&L.
    """
    if side == "YES":
        return bracket_won
    if side == "NO":
        return not bracket_won
    raise ValueError(f"side must be 'YES' or 'NO', got {side!r}")


def position_mark_bid(
    *,
    side: str,
    best_bid: float | Decimal | None,
    best_ask: float | Decimal | None,
) -> float | None:
    """Return the indicative liquidation mark of an open paper position.

    Selling a NO share crosses the YES bid side in reverse, so its exit is the
    mirror of the YES best ask (``1 - ask``). That complement is the documented
    ``relative_value`` contract, not a stored NO book: the collector subscribes
    only YES tokens. A missing quote returns ``None`` rather than a guess.
    """
    if side == "NO":
        return None if best_ask is None else 1.0 - float(best_ask)
    if side == "YES":
        return None if best_bid is None else float(best_bid)
    raise ValueError(f"side must be 'YES' or 'NO', got {side!r}")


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
