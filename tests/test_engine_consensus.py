from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

import pytest

from polyweather.engine.config import ConfigError, load_config
from polyweather.engine.consensus import (
    ConsensusBrake,
    ConsensusRule,
    plan_consensus_entry,
    side_market_probability,
)
from polyweather.engine.decide import (
    BUY,
    NO,
    YES,
    Book,
    Budget,
    Contract,
    Holding,
    Level,
    Policy,
    fee_per_share,
    plan_exit,
)
from scripts.consensus_report import candidates, configured_rule, forecast_scores, replay

POLICY = Policy(fair_value_exit=False)
RULE = ConsensusRule()
RICH = Budget(equity=100.0, cash=100.0, total_exposure=0.0, event_exposure=0.0)


def _book(token: str, *, bids=(), asks=()) -> Book:
    return Book(
        token_id=token,
        bids=tuple(Level(p, s) for p, s in bids),
        asks=tuple(Level(p, s) for p, s in asks),
        tick_size=0.01,
        min_order_size=5.0,
    )


def _contract(token: str, p: float, side: str = NO, p_lcb: float | None = None) -> Contract:
    return Contract("m1", "13°C", side, token, p, p if p_lcb is None else p_lcb)


def test_side_probability_reads_the_yes_book_for_either_side() -> None:
    books = {"y": _book("y", bids=((0.08, 50),), asks=((0.10, 50),))}
    yes = _contract("y", 0.1, side=YES)
    no = _contract("n", 0.9)
    assert side_market_probability(yes, books, "y", "n") == pytest.approx(0.09)
    assert side_market_probability(no, books, "y", "n") == pytest.approx(0.91)


def test_buys_the_favourite_when_model_and_market_agree() -> None:
    books = {"n": _book("n", asks=((0.90, 3.0), (0.93, 100.0), (0.97, 100.0)))}
    budget = Budget(equity=200.0, cash=200.0, total_exposure=0.0, event_exposure=0.0)
    action = plan_consensus_entry([(_contract("n", 0.97), 0.94)], books, POLICY, budget, RULE)
    assert action is not None and action.action == BUY
    # $6 stake (3% of equity); the 0.97 level is above max_price and untouched.
    assert action.expected.notional + action.expected.fee <= 6.0 + 1e-9
    assert action.limit_price == pytest.approx(0.93)
    assert action.reason.startswith("consensus:")


def test_sizes_from_the_ask_so_a_small_account_clears_the_minimum() -> None:
    # 10% of 46.78 USD is 4.68: too little at the 0.95 cap (4.90 shares),
    # but enough for 5 shares at the 0.85 ask actually offered.
    books = {"n": _book("n", asks=((0.85, 100.0),))}
    budget = Budget(equity=46.78, cash=46.78, total_exposure=0.0, event_exposure=0.0)
    rule = ConsensusRule(stake=0.10)
    action = plan_consensus_entry([(_contract("n", 0.97), 0.94)], books, POLICY, budget, rule)
    assert action is not None and action.action == BUY
    assert action.shares >= 5.0
    assert action.expected.notional + action.expected.fee <= 4.678 + 1e-9
    assert action.expected.avg_price == pytest.approx(0.85)


def test_uses_the_event_cap_to_clear_the_minimum_on_a_small_stake() -> None:
    # 3% of 46.78 USD is 1.40: less than the 5-share minimum at 0.90, but the
    # 10% event cap (4.68 USD) can pay for it.
    books = {"n": _book("n", asks=((0.90, 100.0),))}
    budget = Budget(equity=46.78, cash=46.78, total_exposure=0.0, event_exposure=0.0)
    action = plan_consensus_entry(
        [(_contract("n", 0.97), 0.94)], books, POLICY, budget, ConsensusRule()
    )
    assert action is not None and action.action == BUY
    assert action.shares == pytest.approx(5.0)
    assert action.expected.notional + action.expected.fee <= 4.678 + 1e-9


def test_caps_total_open_exposure() -> None:
    books = {"n": _book("n", asks=((0.90, 100.0),))}
    at_cap = Budget(equity=100.0, cash=100.0, total_exposure=29.0, event_exposure=0.0)
    assert plan_consensus_entry([(_contract("n", 0.97), 0.94)], books, POLICY, at_cap, RULE) is None
    with_room = Budget(equity=100.0, cash=100.0, total_exposure=20.0, event_exposure=0.0)
    action = plan_consensus_entry([(_contract("n", 0.97), 0.94)], books, POLICY, with_room, RULE)
    assert action is not None and action.shares >= 5.0


def test_rejects_an_exposure_cap_outside_the_unit_interval() -> None:
    with pytest.raises(ValueError):
        ConsensusRule(max_exposure=0.0)
    with pytest.raises(ValueError):
        ConsensusRule(max_exposure=1.5)


def test_no_entry_when_the_model_lower_bound_is_too_low() -> None:
    books = {"n": _book("n", asks=((0.92, 100.0),))}
    contract = _contract("n", 0.99, p_lcb=0.94)
    assert plan_consensus_entry([(contract, 0.94)], books, POLICY, RICH, RULE) is None


@pytest.mark.parametrize(
    ("p", "market_p", "ask", "budget"),
    [
        (0.93, 0.94, 0.92, RICH),  # the model is not sure enough
        (0.97, 0.80, 0.92, RICH),  # the market does not favour it
        (0.97, None, 0.92, RICH),  # no readable market price
        (0.97, 0.96, 0.96, RICH),  # too expensive
        (0.97, 0.94, 0.92, Budget(100.0, 100.0, 5.0, 5.0)),  # event already entered
        (0.97, 0.94, 0.92, Budget(100.0, 100.0, 0.0, 0.0, allow_entries=False)),
    ],
)
def test_no_entry_without_full_agreement(p, market_p, ask, budget) -> None:
    books = {"n": _book("n", asks=((ask, 100.0),))}
    candidates = [(_contract("n", p), market_p)]
    assert plan_consensus_entry(candidates, books, POLICY, budget, RULE) is None


def test_consensus_positions_are_held_until_take_profit() -> None:
    holding = Holding("n", NO, "m1", 10.0, 9.0)
    # The model says 0.90 but the bid of 0.95 is not sold on fair value.
    assert plan_exit(holding, _contract("n", 0.90), _book("n", bids=((0.95, 50),)), POLICY) is None
    sell = plan_exit(holding, _contract("n", 0.90), _book("n", bids=((0.99, 50),)), POLICY)
    assert sell is not None and sell.reason.startswith("take_profit")


def test_config_selects_consensus_and_disables_fair_value_exits() -> None:
    config = load_config({"ENGINE_STRATEGY": "consensus", "ENGINE_CONSENSUS_STAKE": "0.03"})
    assert config.strategy == "consensus"
    assert config.consensus.min_market == 0.93
    assert config.consensus.stake == 0.03
    assert config.consensus.max_exposure == 0.30
    assert config.policy.fair_value_exit is False
    assert load_config({}).strategy == "edge"
    assert load_config({}).policy.fair_value_exit is True
    with pytest.raises(ConfigError):
        load_config({"ENGINE_STRATEGY": "yolo"})
    with pytest.raises(ConfigError):
        load_config({"ENGINE_CONSENSUS_MAX_PRICE": "1.5"})
    with pytest.raises(ConfigError):
        load_config({"ENGINE_CONSENSUS_MAX_EXPOSURE": "0"})


LOSSES_ONLY = ConsensusBrake(drawdown=1.0)


@pytest.mark.parametrize(
    ("brake", "pnls", "tripped"),
    [
        (ConsensusBrake(), [], False),
        (ConsensusBrake(), [0.6] * 9 + [-4.5], False),  # one loss in ten
        (ConsensusBrake(), [-5.0] + [0.4] * 8, False),  # net negative, drawdown 5 < 15
        (LOSSES_ONLY, [-4.5, 0.5, -4.5, 0.5, -4.5], True),  # three losses in the last ten
        (LOSSES_ONLY, [-4.5, -4.5] + [0.5] * 8 + [-4.5], False),  # third loss is 11th
        (ConsensusBrake(), [-10.5] + [0.5] * 10 + [-10.5] + [0.5] * 20, True),  # 16 off peak
        (ConsensusBrake(), [-8.0] + [0.5] * 20 + [-8.0], False),  # recovered in between
    ],
)
def test_brake_trips_on_losses_or_a_drawdown(
    brake: ConsensusBrake, pnls: list[float], tripped: bool
) -> None:
    assert (brake.reason(pnls, bankroll=100.0) is not None) is tripped


def test_brake_with_zero_losses_is_disabled() -> None:
    assert ConsensusBrake(max_losses=0).reason([-1.0] * 20, bankroll=10.0) is None


def test_config_reads_the_brake_and_reset_time() -> None:
    config = load_config(
        {
            "ENGINE_CONSENSUS_BRAKE_LOSSES": "2",
            "ENGINE_CONSENSUS_BRAKE_DRAWDOWN": "0.2",
            "ENGINE_CONSENSUS_RESET_AT": "2026-12-15T00:00Z",
        }
    )
    assert config.consensus_brake.max_losses == 2
    assert config.consensus_brake.drawdown == 0.2
    assert load_config({}).policy.take_profit == 0.98
    assert config.consensus_reset_at == datetime(2026, 12, 15, tzinfo=UTC)
    assert config.public()["consensus_reset_at"] == "2026-12-15T00:00:00+00:00"
    with pytest.raises(ConfigError):
        load_config({"ENGINE_CONSENSUS_RESET_AT": "2026-12-15T00:00"})  # no offset
    with pytest.raises(ConfigError):
        load_config({"ENGINE_CONSENSUS_RESET_AT": "tomorrow"})


def test_replay_includes_an_ask_at_the_max_price() -> None:
    slot = datetime(2026, 12, 14, 6, 0, tzinfo=UTC)
    rows = [("a", date(2026, 12, 14), slot, 0.01, 0.03, 0.12, 0.14, 0.95, False)]
    result = replay(candidates(rows), min_market=0.85, min_model=0.95, max_price=0.95)
    assert (result.events, result.losses) == (1, 0)


def test_report_defaults_follow_the_active_engine_settings() -> None:
    assert configured_rule({}) == (0.93, 0.95, 0.95)
    assert configured_rule(
        {
            "ENGINE_CONSENSUS_MIN_MARKET": "0.90",
            "ENGINE_CONSENSUS_MIN_MODEL": "0.96",
            "ENGINE_CONSENSUS_MAX_PRICE": "0.93",
        }
    ) == (0.90, 0.96, 0.93)


def test_replay_buys_the_first_qualifying_side_per_event() -> None:
    slot = datetime(2026, 12, 14, 6, 0, tzinfo=UTC)
    day = date(2026, 12, 14)
    rows = [
        # Event a: NO qualifies at 06:00 (market 0.88, bound 0.97, ask 0.90) and wins.
        ("a", day, slot, 0.01, 0.03, 0.12, 0.14, 0.90, False),
        ("a", day, slot + timedelta(minutes=30), 0.01, 0.02, 0.05, 0.06, 0.96, False),
        # Event b: the model agrees but the market does not favour it.
        ("b", day, slot, 0.01, 0.03, 0.30, 0.32, 0.72, True),
        # Event c: qualifies on YES and loses.
        ("c", day, slot, 0.97, 0.99, 0.90, 0.92, 0.10, False),
    ]
    result = replay(candidates(rows), min_market=0.85, min_model=0.95, max_price=0.95)
    assert (result.events, result.losses) == (2, 1)
    cost_a = 0.90 + fee_per_share(0.90, 0.01)
    cost_c = 0.92 + fee_per_share(0.92, 0.01)
    assert result.pnl == pytest.approx((1 - cost_a) - cost_c)


def test_replay_gates_each_side_on_its_own_lower_bound() -> None:
    slot = datetime(2026, 12, 14, 6, 0, tzinfo=UTC)
    day = date(2026, 12, 14)
    rows = [
        # YES: lower bound 0.93 is below the gate even though the upper is above it.
        ("yes", day, slot, 0.93, 0.99, 0.94, 0.94, None, True),
        # NO: one minus the YES upper bound is 0.92, below the gate.
        ("no", day, slot, 0.01, 0.08, 0.06, None, 0.94, False),
        # Recorded before the bounds were stored: unknown, so never a candidate.
        ("old", day, slot, None, None, 0.94, 0.94, 0.07, True),
    ]
    items = candidates(rows)
    assert {item.event_id for item in items} == {"yes", "no"}
    assert replay(items, min_market=0.93, min_model=0.95, max_price=0.95).events == 0
    assert replay(items, min_market=0.93, min_model=0.915, max_price=0.95).events == 2


def test_replay_takes_the_widest_margin_within_a_slot() -> None:
    slot = datetime(2026, 12, 14, 6, 0, tzinfo=UTC)
    day = date(2026, 12, 14)
    rows = [
        ("a", day, slot, 0.96, 0.99, 0.94, 0.95, None, False),
        ("a", day, slot, 0.98, 0.99, 0.94, 0.94, None, True),
    ]
    result = replay(candidates(rows), min_market=0.93, min_model=0.95, max_price=0.95)
    assert (result.events, result.losses) == (1, 0)


def test_forecast_scores_compare_the_same_predictions() -> None:
    scores = forecast_scores([(0.8, 0.6, 0.73, 0.9, True), (0.2, 0.4, 0.27, 0.1, False)])
    assert scores == pytest.approx(
        {
            "analog": -math.log(0.8),
            "forecast": -math.log(0.6),
            "blend": -math.log(0.73),
            "market": -math.log(0.9),
        }
    )
