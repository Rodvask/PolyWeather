"""Paper execution adapter for the shared order intent contract."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from polyweather.execution.strategy import OrderPlan
from polyweather.models.economics import PaperFill, paper_fill_asks


@dataclass(frozen=True, slots=True)
class PaperExecution:
    plan: OrderPlan
    fill: PaperFill
    net_edge: float


def execute_paper(
    plan: OrderPlan,
    asks: Iterable[tuple[float, float]],
    *,
    fee_rate: float,
    min_order_size: float,
) -> PaperExecution | None:
    """Execute an intent against a point-in-time ask ladder."""
    fill = paper_fill_asks(
        asks,
        max_shares=plan.intent.quantity,
        max_price=plan.intent.limit_price,
        fee_rate=fee_rate,
        min_order_size=min_order_size,
    )
    if fill is None:
        return None
    net_edge = plan.probability_lcb - fill.average_price - fill.fee_per_share
    return PaperExecution(plan=plan, fill=fill, net_edge=net_edge)
