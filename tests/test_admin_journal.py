from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from polyweather.admin.store import (
    _calibration,
    _disagrees,
    _journal_entry,
    _market_p,
    _position,
    _risk_reward,
)

NOW = datetime(2031, 3, 10, 18, 0, tzinfo=UTC)


def _row(**overrides: Any) -> dict[str, Any]:
    """An engine_positions row joined with its fills, as ``_POSITIONS_SQL`` returns it."""
    row: dict[str, Any] = {
        "token_id": "tok",
        "event_id": "evt",
        "event_slug": "evt",
        "station_id": "st",
        "city": "Chicago",
        "target_date": NOW.date(),
        "market_id": "m",
        "bracket_label": "64-65",
        "side": "YES",
        "shares": 0,
        "cost": 0,
        "realized_pnl": 0,
        "status": "closed",
        "opened_at": NOW - timedelta(hours=2),
        "updated_at": NOW,
        "closed_at": NOW,
        "mark_bid": None,
        "mark_at": None,
        "settle_value": None,
        "bought_shares": 10,
        "bought_cost": 8.1,
        "bought_notional": 8.0,
        "entry_prob": 0.9,
        "exit_reason": None,
        "sold_shares": None,
        "sold_proceeds": None,
        "fees": 0.1,
    }
    row.update(overrides)
    return row


def test_market_p_uses_the_yes_mid_then_the_no_book() -> None:
    assert _market_p(0.40, 0.44, 0.50, 0.60) == pytest.approx(0.42)
    assert _market_p(None, 0.44, 0.80, 0.84) == pytest.approx(0.18)
    # One-sided books on both tokens carry no mid.
    assert _market_p(0.40, None, 0.80, None) is None


def test_disagreement_threshold_is_inclusive_despite_float_noise() -> None:
    assert _disagrees(0.7 - 0.45)  # 0.24999999999999994
    assert _disagrees(-0.3)
    assert not _disagrees(0.249)
    assert not _disagrees(None)


@pytest.mark.parametrize(
    ("overrides", "exit_route", "reason", "outcome"),
    [
        ({"status": "open", "closed_at": None, "shares": 10, "cost": 8.1}, "open", None, "open"),
        ({"status": "settled", "settle_value": 1, "realized_pnl": 1.9}, "settled_won", None, "win"),
        (
            {"status": "settled", "settle_value": 0, "realized_pnl": -8.1},
            "settled_lost",
            None,
            "loss",
        ),
        (
            {"exit_reason": "fair_value: bid=0.040 p=0.014", "realized_pnl": -7.7},
            "sold",
            "fair_value",
            "loss",
        ),
        (
            {"exit_reason": "take_profit: bid=0.970", "realized_pnl": 1.5},
            "sold",
            "take_profit",
            "win",
        ),
    ],
)
def test_journal_exit_route_and_outcome(
    overrides: dict[str, Any], exit_route: str, reason: str | None, outcome: str
) -> None:
    entry = _journal_entry(_row(**overrides), NOW)
    assert (entry["exit"], entry["exit_reason"], entry["outcome"]) == (exit_route, reason, outcome)
    assert entry["entry_price"] == pytest.approx(0.8)
    assert entry["invested"] == pytest.approx(8.1)


def _trade(prob: float, outcome: str, price: float = 0.8) -> dict[str, Any]:
    return {"entry_prob": prob, "outcome": outcome, "entry_price": price, "realized_pnl": 0.0}


def test_calibration_bucket_edges_and_low_bucket() -> None:
    calibration = _calibration(
        [
            _trade(0.70, "loss"),
            _trade(0.85, "win"),
            _trade(0.8999, "loss"),
            _trade(1.0, "win"),
            _trade(0.97, "open"),
        ],
    )
    # Entries below 0.80 get their own bucket; open positions are left out.
    assert [(b["lo"], b["hi"], b["trades"], b["wins"]) for b in calibration["buckets"]] == [
        (0.0, 0.8, 1, 0),
        (0.8, 0.85, 0, 0),
        (0.85, 0.9, 2, 1),
        (0.9, 0.95, 0, 0),
        (0.95, 1.0, 1, 1),
    ]
    assert calibration["buckets"][2]["win_rate"] == 0.5
    assert calibration["buckets"][2]["avg_p"] == pytest.approx((0.85 + 0.8999) / 2)
    assert calibration["totals"]["trades"] == 4


def test_position_exit_reason_is_the_rule_of_the_last_sell() -> None:
    assert _position(_row(exit_reason="take_profit: bid=0.996 p=0.991"), NOW)["exit_reason"] == (
        "take_profit"
    )
    assert _position(_row(status="settled", settle_value=0), NOW)["exit_reason"] is None


def test_risk_reward_compares_average_win_and_loss() -> None:
    pnls = [1.0, 2.0, -9.0, 0.0]
    risk = _risk_reward({"realized_pnl": pnl} for pnl in pnls)
    # Break-even trades count toward the total but are neither wins nor losses.
    assert (risk["trades"], risk["wins"], risk["losses"]) == (4, 2, 1)
    assert risk["win_rate"] == 0.5
    assert (risk["avg_win"], risk["avg_loss"]) == (1.5, 9.0)
    assert risk["profit_factor"] == pytest.approx(3 / 9)
    empty = _risk_reward([{"realized_pnl": 2.0}])
    assert (empty["avg_loss"], empty["profit_factor"]) == (None, None)
    assert _risk_reward([])["win_rate"] is None
