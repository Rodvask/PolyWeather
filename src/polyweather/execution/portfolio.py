"""Paper portfolio state derived from shadow decisions.

The risk gate remains pure. This adapter converts unresolved shadow BUYs into
exposure keys and settled shadow BUYs into realized P&L. Equity is realized
cash plus bankroll: open positions are carried at cost (no mark-to-market), so
their cost cancels between cash and position value.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from polyweather.domain.shadow import ShadowPnl, ShadowPosition
from polyweather.execution.risk import RiskState, make_event_key, make_station_key


@dataclass(frozen=True, slots=True)
class PaperPortfolio:
    bankroll: float
    realized_pnl: float
    realized_pnl_today: float
    peak_equity: float
    current_equity: float
    drawdown_fraction: float
    open_positions: int
    state: RiskState


def build_paper_portfolio(
    positions: Iterable[ShadowPosition],
    pnls: Iterable[ShadowPnl],
    *,
    bankroll: float,
    as_of: datetime,
) -> PaperPortfolio:
    """Build exposure and performance as of ``as_of`` (timezone-aware UTC)."""
    if bankroll <= 0.0:
        raise ValueError("bankroll must be positive")
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")

    event_notional: dict[str, float] = {}
    station_notional: dict[str, float] = {}
    open_positions = 0
    for position in positions:
        if position.notional < 0.0:
            raise ValueError("position notional must be non-negative")
        event_key = make_event_key(
            position.event_id,
            position.station_id,
            position.statistic,
            position.target_date,
        )
        station_key = make_station_key(position.station_id, position.target_date)
        event_notional[event_key] = event_notional.get(event_key, 0.0) + position.notional
        station_notional[station_key] = station_notional.get(station_key, 0.0) + position.notional
        open_positions += 1

    settled: list[ShadowPnl] = []
    for pnl in pnls:
        if pnl.settled_at.tzinfo is None:
            raise ValueError("settled_at must be timezone-aware")
        if pnl.settled_at <= as_of:
            settled.append(pnl)
    settled.sort(key=lambda row: row.settled_at)

    cumulative = 0.0
    peak_equity = bankroll
    current_equity = bankroll
    for row in settled:
        cumulative += row.pnl
        current_equity = bankroll + cumulative
        peak_equity = max(peak_equity, current_equity)
    drawdown = max(0.0, (peak_equity - current_equity) / peak_equity)
    drawdown = min(1.0, drawdown)
    realized_today = sum(row.pnl for row in settled if row.settled_at.date() == as_of.date())
    state = RiskState(
        event_notional=event_notional,
        station_notional=station_notional,
        total_notional=sum(event_notional.values()),
        open_events=frozenset(event_notional),
        realized_pnl_today=realized_today,
        drawdown_fraction=drawdown,
    )
    return PaperPortfolio(
        bankroll=bankroll,
        realized_pnl=cumulative,
        realized_pnl_today=realized_today,
        peak_equity=peak_equity,
        current_equity=current_equity,
        drawdown_fraction=drawdown,
        open_positions=open_positions,
        state=state,
    )
