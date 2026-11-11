"""Dry-run preflight: risk-approve order plans in edge order."""

from __future__ import annotations

from dataclasses import dataclass, replace

from polyweather.execution.orders import OrderIntent, client_order_id
from polyweather.execution.risk import (
    RiskDecision,
    RiskLimits,
    RiskState,
    apply_risk_decision,
    evaluate_order,
    order_event_key,
)
from polyweather.execution.strategy import OrderPlan


@dataclass(frozen=True, slots=True)
class PreflightItem:
    plan: OrderPlan
    decision: RiskDecision
    intent: OrderIntent | None


@dataclass(frozen=True, slots=True)
class PreflightResult:
    approved: tuple[PreflightItem, ...]
    rejected: tuple[PreflightItem, ...]
    state: RiskState


def preflight_plans(
    plans: list[OrderPlan],
    limits: RiskLimits,
    *,
    state: RiskState | None = None,
) -> PreflightResult:
    """Evaluate candidates best-edge first and return approved intents.

    Only the first approved candidate for an event can pass: later brackets in
    the same event are rejected by the risk gate as ``event_already_open``.
    Resized approvals receive a new deterministic client order id because
    quantity is part of the idempotency key.
    """
    current = state if state is not None else RiskState()
    approved: list[PreflightItem] = []
    rejected: list[PreflightItem] = []
    ordered = sorted(
        plans,
        key=lambda plan: (
            -plan.expected_edge,
            order_event_key(plan),
            plan.bracket_label,
        ),
    )
    for plan in ordered:
        decision = evaluate_order(plan, limits, current)
        if not decision.allowed:
            rejected.append(PreflightItem(plan=plan, decision=decision, intent=None))
            continue
        if decision.reason == "approved_resized":
            quantity = decision.approved_quantity
            intent = replace(
                plan.intent,
                client_order_id=client_order_id(
                    plan.prediction_id,
                    plan.token_id,
                    plan.config_hash,
                    quantity,
                ),
                quantity=quantity,
            )
        else:
            intent = plan.intent
        approved.append(PreflightItem(plan=plan, decision=decision, intent=intent))
        current = apply_risk_decision(current, plan, decision)
    return PreflightResult(
        approved=tuple(approved),
        rejected=tuple(rejected),
        state=current,
    )
