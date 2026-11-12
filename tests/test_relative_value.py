from __future__ import annotations

from decimal import Decimal

import pytest

from polyweather.execution.relative_value import pair_capacity, relative_value_edge
from scripts.relative_value_report import prediction_group_key


def test_relative_value_uses_complement_and_both_fees() -> None:
    result = relative_value_edge(
        probability_lcb_k=Decimal("0.4"),
        probability_ucb_j=Decimal("0.2"),
        yes_ask_k=Decimal("0.5"),
        yes_bid_j=Decimal("0.3"),
        fee_rate=Decimal("0.05"),
    )

    assert result.value_lcb == Decimal("1.2")
    assert result.cost == Decimal("1.2")
    assert result.fee == Decimal("0.023")
    assert result.edge == Decimal("-0.023")


def test_relative_value_detects_positive_edge() -> None:
    result = relative_value_edge(
        probability_lcb_k=Decimal("0.6"),
        probability_ucb_j=Decimal("0.1"),
        yes_ask_k=Decimal("0.55"),
        yes_bid_j=Decimal("0.15"),
        fee_rate=Decimal("0.05"),
    )

    assert result.value_lcb == Decimal("1.5")
    assert result.cost == Decimal("1.4")
    assert result.fee == Decimal("0.01875")
    assert result.edge == Decimal("0.08125")


def test_relative_value_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        relative_value_edge(
            probability_lcb_k=Decimal("1.1"),
            probability_ucb_j=Decimal("0.2"),
            yes_ask_k=Decimal("0.5"),
            yes_bid_j=Decimal("0.3"),
            fee_rate=Decimal("0.05"),
        )
    with pytest.raises(ValueError):
        relative_value_edge(
            probability_lcb_k=Decimal("0.4"),
            probability_ucb_j=Decimal("-0.1"),
            yes_ask_k=Decimal("0.5"),
            yes_bid_j=Decimal("0.3"),
            fee_rate=Decimal("0.05"),
        )
    with pytest.raises(ValueError):
        relative_value_edge(
            probability_lcb_k=Decimal("0.4"),
            probability_ucb_j=Decimal("0.2"),
            yes_ask_k=Decimal("1.1"),
            yes_bid_j=Decimal("0.3"),
            fee_rate=Decimal("0.05"),
        )
    with pytest.raises(ValueError):
        relative_value_edge(
            probability_lcb_k=Decimal("0.4"),
            probability_ucb_j=Decimal("0.2"),
            yes_ask_k=Decimal("0.5"),
            yes_bid_j=Decimal("0.3"),
            fee_rate=Decimal("1"),
        )


def test_prediction_groups_are_scoped_to_one_event() -> None:
    v1 = prediction_group_key("polymarket_global:KMIA", "highest", "1347310")
    v2 = prediction_group_key("polymarket_global:KMIA", "highest", "1347999")

    assert v1 == ("polymarket_global:KMIA", "highest", "1347310")
    assert v2 is not None
    assert v1 != v2
    assert prediction_group_key("polymarket_global:KMIA", "highest", None) is None
    assert prediction_group_key("polymarket_global:KMIA", "highest", "") is None


def test_pair_capacity_is_the_binding_leg() -> None:
    assert pair_capacity(
        yes_ask_size_k=Decimal("120"),
        yes_bid_size_j=Decimal("35"),
    ) == Decimal("35")
    assert pair_capacity(
        yes_ask_size_k=Decimal("0"),
        yes_bid_size_j=Decimal("35"),
    ) == Decimal("0")
    with pytest.raises(ValueError):
        pair_capacity(
            yes_ask_size_k=Decimal("-1"),
            yes_bid_size_j=Decimal("35"),
        )
    with pytest.raises(ValueError):
        pair_capacity(
            yes_ask_size_k=Decimal("1"),
            yes_bid_size_j=Decimal("-1"),
        )
