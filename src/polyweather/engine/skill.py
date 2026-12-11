"""Does the model know more than the market?

Every entry bets the model's probability against the market price, so it only
pays if the model is the better forecaster where the engine trades. The engine
records, every ``SAMPLE_MINUTES`` per bracket, the model probability next to the
market-implied one and later the resolution. ``Skill`` compares their log loss
over resolved predictions of tradable states (anchored day, high turned) and
gates entries until the model has proven itself on enough of them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

SAMPLE_MINUTES = 30
# Brackets the market has all but decided teach nothing about who forecasts better.
IN_PLAY = (0.03, 0.97)
# A wider spread makes the mid a poor reading of the market's probability.
MAX_SPREAD = 0.10
# Probabilities are clipped before the log so one 0 or 1 cannot dominate.
CLIP = 0.005
# Predictions of one event are correlated; demand several independent days.
MIN_EVENTS = 20


def _mid(bid: float | None, ask: float | None, max_spread: float | None) -> float | None:
    if bid is None or ask is None:
        return None
    if max_spread is not None and ask - bid > max_spread + 1e-9:
        return None
    return (bid + ask) / 2


def market_probability(
    yes_bid: float | None,
    yes_ask: float | None,
    no_bid: float | None,
    no_ask: float | None,
    *,
    max_spread: float | None = None,
) -> float | None:
    """Market-implied YES probability: the YES mid, else one minus the NO mid."""
    yes = _mid(yes_bid, yes_ask, max_spread)
    if yes is not None:
        return yes
    no = _mid(no_bid, no_ask, max_spread)
    return None if no is None else 1.0 - no


def in_play(market_p: float) -> bool:
    return IN_PLAY[0] < market_p < IN_PLAY[1]


def sample_slot(now: datetime) -> datetime:
    """Start of the ``SAMPLE_MINUTES`` slot holding ``now``."""
    floored = now.replace(second=0, microsecond=0)
    return floored - timedelta(minutes=floored.minute % SAMPLE_MINUTES)


def log_loss(p: float, outcome: bool) -> float:
    p = min(max(p, CLIP), 1.0 - CLIP)
    return -math.log(p if outcome else 1.0 - p)


@dataclass(frozen=True, slots=True)
class Skill:
    """Log loss of the model and of the market over the same resolved predictions."""

    n: int
    events: int
    model_loss: float | None
    market_loss: float | None
    min_n: int

    @property
    def proven(self) -> bool:
        return (
            self.n >= self.min_n
            and self.events >= MIN_EVENTS
            and self.model_loss is not None
            and self.market_loss is not None
            and self.model_loss < self.market_loss
        )

    @property
    def allows_entries(self) -> bool:
        """``min_n == 0`` disables the gate."""
        return self.min_n == 0 or self.proven

    def public(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "events": self.events,
            "model_loss": self.model_loss,
            "market_loss": self.market_loss,
            "min_n": self.min_n,
            "min_events": MIN_EVENTS,
            "proven": self.proven,
            "allows_entries": self.allows_entries,
        }
