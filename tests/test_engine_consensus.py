from __future__ import annotations

import pytest

from polyweather.engine.config import ConfigError, load_config
from polyweather.engine.consensus import (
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
    plan_exit,
)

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


def _contract(token: str, p: float, side: str = NO) -> Contract:
    return Contract("m1", "13°C", side, token, p, p - 0.03)


def test_side_probability_reads_the_yes_book_for_either_side() -> None:
    books = {"y": _book("y", bids=((0.08, 50),), asks=((0.10, 50),))}
    yes = _contract("y", 0.1, side=YES)
    no = _contract("n", 0.9)
    assert side_market_probability(yes, books, "y", "n") == pytest.approx(0.09)
    assert side_market_probability(no, books, "y", "n") == pytest.approx(0.91)


def test_buys_the_favourite_when_model_and_market_agree() -> None:
    books = {"n": _book("n", asks=((0.90, 3.0), (0.93, 100.0), (0.97, 100.0)))}
    action = plan_consensus_entry([(_contract("n", 0.97), 0.91)], books, POLICY, RICH, RULE)
    assert action is not None and action.action == BUY
    # $5 stake (5% of equity); the 0.97 level is above max_price and untouched.
    assert action.expected.notional <= 5.0
    assert action.limit_price == pytest.approx(0.93)
    assert action.reason.startswith("consensus:")


@pytest.mark.parametrize(
    ("p", "market_p", "ask", "budget"),
    [
        (0.93, 0.91, 0.92, RICH),  # the model is not sure enough
        (0.97, 0.80, 0.92, RICH),  # the market does not favour it
        (0.97, None, 0.92, RICH),  # no readable market price
        (0.97, 0.96, 0.96, RICH),  # too expensive
        (0.97, 0.91, 0.92, Budget(100.0, 100.0, 5.0, 5.0)),  # event already entered
        (0.97, 0.91, 0.92, Budget(100.0, 100.0, 0.0, 0.0, allow_entries=False)),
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
    assert config.consensus.stake == 0.03
    assert config.policy.fair_value_exit is False
    assert load_config({}).strategy == "edge"
    assert load_config({}).policy.fair_value_exit is True
    with pytest.raises(ConfigError):
        load_config({"ENGINE_STRATEGY": "yolo"})
    with pytest.raises(ConfigError):
        load_config({"ENGINE_CONSENSUS_MAX_PRICE": "1.5"})
