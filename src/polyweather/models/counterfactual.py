"""Counterfactual execution of settled forecasts under a common order policy.

The promotion gate must measure the model, not the subset of orders that the
live strategy happened to place. This module replays every bracket prediction
against the point-in-time ask ladder saved at the run timestamp, selects the
best executable bracket per event, and settles it with the official label.
Versions therefore face the same sizing, fee, and one-YES-per-event rules.

It is intentionally read-only and deterministic; the caller supplies the book
loader so the same code can run against PostgreSQL, fixtures, or a notebook.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from polyweather.data.clob import OrderBook
from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket, Unit
from polyweather.domain.settlement import convert_temperature
from polyweather.domain.shadow import shadow_pnl
from polyweather.execution import OrderPolicy, execute_paper, plan_buy_order

BookLoader = Callable[[str, datetime], tuple[datetime, OrderBook] | None]


@dataclass(frozen=True, slots=True)
class ReplayPrediction:
    """One settled bracket prediction with the book observed at run time."""

    run_id: int
    model_version: str
    target_date: date
    run_as_of: datetime
    prediction_id: int
    station_id: str
    statistic: str
    event_id: str | None
    market_id: str
    token_id: str | None
    bracket: Bracket
    probability_lcb: float
    label_value: Decimal | None
    label_unit: Unit | None


@dataclass(frozen=True, slots=True)
class _Candidate:
    row: ReplayPrediction
    best_ask: float | None
    shares: float
    notional: float
    fee: float
    average_price: float
    net_edge: float
    won: bool


def _event_key(row: ReplayPrediction) -> str:
    return row.event_id or f"{row.station_id}|{row.statistic}|{row.target_date.isoformat()}"


def replay_counterfactual(
    rows: Iterable[ReplayPrediction],
    *,
    load_book: BookLoader,
    policy: OrderPolicy,
    max_book_age_seconds: float = 300.0,
) -> dict[str, dict[str, float | int]]:
    """Return per-version execution economics from settled predictions.

    A ladder is usable only when every bracket has a label, all brackets share
    one unit, and exactly one bracket wins. A label in the other unit is
    converted to the bracket unit; a missing label or a mixed-unit ladder
    discards the whole event, matching the probabilistic report's fail-closed
    rule.

    ``n_decisions`` counts brackets with a fresh point-in-time book;
    ``n_orders`` counts executable candidates above ``policy.min_edge``;
    ``n_filled`` counts the selected one-per-event trades. ``fill_rate`` is
    ``n_filled / n_orders`` (kept consistent with shadow evaluation), and
    ``avg_slippage`` is share-weighted fill price minus best ask for selected
    trades. Only selected settled trades contribute P&L.
    """
    if max_book_age_seconds <= 0.0:
        raise ValueError("max_book_age_seconds must be positive")

    groups: dict[tuple[str, int, str], list[ReplayPrediction]] = defaultdict(list)
    for row in rows:
        groups[(row.model_version, row.run_id, _event_key(row))].append(row)

    economics: dict[str, dict[str, float | int]] = {}
    for (model_version, _run_id, _event_key_value), group in groups.items():
        if any(row.label_value is None or row.label_unit is None for row in group):
            continue
        if len({row.bracket.unit for row in group}) != 1:
            continue
        outcomes = [
            bracket_contains(
                row.bracket,
                convert_temperature(
                    row.label_value,
                    row.label_unit,
                    row.bracket.unit,
                ),
            )
            for row in group
            if row.label_value is not None
        ]
        if sum(outcomes) != 1:
            continue

        metrics = economics.setdefault(
            model_version,
            {
                "n_decisions": 0,
                "n_orders": 0,
                "n_filled": 0,
                "n_settled": 0,
                "notional": 0.0,
                "fees": 0.0,
                "net_pnl": 0.0,
                "wins": 0,
                "slip_weight": 0.0,
                "slip_shares": 0.0,
            },
        )
        candidates: list[_Candidate] = []
        for row, won in zip(group, outcomes, strict=True):
            if row.token_id is None:
                continue
            loaded = load_book(row.token_id, row.run_as_of)
            if loaded is None:
                continue
            observed_at, book = loaded
            age = (row.run_as_of - observed_at).total_seconds()
            if age < 0.0 or age > max_book_age_seconds:
                continue
            if book.tick_size is None or book.min_order_size is None:
                continue
            tick_size = float(book.tick_size)
            venue_min = float(book.min_order_size)
            if tick_size <= 0.0 or venue_min <= 0.0:
                continue
            asks = [(float(level.price), float(level.size)) for level in book.asks]
            metrics["n_decisions"] += 1
            plan = plan_buy_order(
                prediction_id=row.prediction_id,
                event_id=row.event_id,
                target_date=row.target_date,
                station_id=row.station_id,
                statistic=row.statistic,
                market_id=row.market_id,
                token_id=row.token_id,
                bracket_label=row.bracket.label,
                probability_lcb=row.probability_lcb,
                venue_min_order_size=venue_min,
                asks=asks,
                policy=policy,
                tick_size=tick_size,
                config_hash="counterfactual",
                created_at=row.run_as_of,
                best_bid=(
                    None if book.best_bid is None else float(book.best_bid.price)
                ),
            )
            if plan is None:
                continue
            execution = execute_paper(
                plan,
                asks,
                fee_rate=policy.fee_rate,
                min_order_size=policy.min_order_size,
            )
            if execution is None or execution.net_edge < policy.min_edge:
                continue
            fill = execution.fill
            metrics["n_orders"] += 1
            candidates.append(
                _Candidate(
                    row=row,
                    best_ask=(float(book.best_ask.price) if book.best_ask else None),
                    shares=fill.shares,
                    notional=fill.notional,
                    fee=fill.fee,
                    average_price=fill.average_price,
                    net_edge=execution.net_edge,
                    won=won,
                ),
            )

        if not candidates:
            continue
        winner = max(candidates, key=lambda candidate: candidate.net_edge)
        # Multiple brackets in one event are mutually exclusive. Pick the best
        # executable edge, matching the shadow strategy, and leave the rest
        # unexecuted.
        metrics["n_filled"] += 1
        metrics["n_settled"] += 1
        metrics["notional"] += winner.notional
        metrics["fees"] += winner.fee
        metrics["wins"] += int(winner.won)
        metrics["net_pnl"] += shadow_pnl(
            shares=winner.shares,
            notional=winner.notional,
            fee=winner.fee,
            won=winner.won,
        )
        if winner.best_ask is not None:
            metrics["slip_weight"] += (winner.average_price - winner.best_ask) * winner.shares
            metrics["slip_shares"] += winner.shares

    result: dict[str, dict[str, float | int]] = {}
    for version, raw in economics.items():
        n_decisions = int(raw["n_decisions"])
        if n_decisions == 0:
            continue
        n_orders = int(raw["n_orders"])
        n_filled = int(raw["n_filled"])
        n_settled = int(raw["n_settled"])
        notional = float(raw["notional"])
        fees = float(raw["fees"])
        net_pnl = float(raw["net_pnl"])
        slip_shares = float(raw["slip_shares"])
        result[version] = {
            "n_decisions": n_decisions,
            "n_orders": n_orders,
            "n_filled": n_filled,
            "n_settled": n_settled,
            "notional": notional,
            "fees": fees,
            "net_pnl": net_pnl,
            "wins": int(raw["wins"]),
            "roi": net_pnl / (notional + fees) if notional + fees else 0.0,
            "fill_rate": n_filled / n_orders if n_orders else 0.0,
            "avg_slippage": (
                float(raw["slip_weight"]) / slip_shares if slip_shares else 0.0
            ),
        }
    return result
