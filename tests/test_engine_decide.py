from __future__ import annotations

import pytest

from polyweather.engine.decide import (
    BUY,
    NO,
    SELL,
    YES,
    Book,
    Budget,
    Contract,
    Holding,
    Level,
    Policy,
    decide_event,
    fee_per_share,
    plan_entry,
    plan_exit,
)

POLICY = Policy(min_prob=0.80, min_edge=0.05, fee_rate=0.01)
RICH = Budget(equity=100.0, cash=100.0, total_exposure=0.0, event_exposure=0.0)


def _book(token: str, *, bids=(), asks=(), min_size: float = 5.0) -> Book:
    return Book(
        token_id=token,
        bids=tuple(Level(p, s) for p, s in bids),
        asks=tuple(Level(p, s) for p, s in asks),
        tick_size=0.01,
        min_order_size=min_size,
    )


def _contract(
    token: str, side: str = YES, p: float = 0.97, p_lcb: float = 0.95, market: str = "m1"
) -> Contract:
    return Contract(market_id=market, label="70-71°F", side=side, token_id=token, p=p, p_lcb=p_lcb)


def test_entry_buys_only_levels_that_clear_the_edge_after_fees() -> None:
    contract = _contract("y")
    book = _book("y", asks=((0.85, 6.0), (0.88, 100.0), (0.95, 100.0)))
    action = plan_entry(contract, book, POLICY, RICH)
    assert action is not None and action.action == BUY
    # limit = floor(0.95 - 0.05 - fee) = 0.89: the 0.95 level is never touched.
    assert action.limit_price == pytest.approx(0.89)
    # $10 cap (10% of equity) at the limit's unit cost buys ~11.2 shares.
    assert action.shares == pytest.approx(11.22, abs=0.01)
    cost = 6 * 0.85 + (action.shares - 6) * 0.88
    assert action.expected.notional == pytest.approx(cost)
    unit = (cost + action.expected.fee) / action.shares
    assert action.edge == pytest.approx(0.95 - unit)
    assert action.edge >= POLICY.min_edge


@pytest.mark.parametrize(
    ("contract", "asks", "budget"),
    [
        # Below min_prob even though the price is cheap.
        (_contract("y", p=0.79, p_lcb=0.70), ((0.10, 100.0),), RICH),
        # Edge after fees is below min_edge.
        (_contract("y"), ((0.91, 100.0),), RICH),
        # Cash only buys fewer shares than the exchange minimum.
        (
            _contract("y"),
            ((0.80, 100.0),),
            Budget(equity=100.0, cash=3.0, total_exposure=0.0, event_exposure=0.0),
        ),
        # The event already uses its 25% budget.
        (
            _contract("y"),
            ((0.80, 100.0),),
            Budget(equity=100.0, cash=100.0, total_exposure=25.0, event_exposure=25.0),
        ),
        # Daily loss limit pauses entries.
        (
            _contract("y"),
            ((0.80, 100.0),),
            Budget(
                equity=100.0,
                cash=100.0,
                total_exposure=0.0,
                event_exposure=0.0,
                allow_entries=False,
            ),
        ),
    ],
)
def test_entry_rejections(contract: Contract, asks, budget: Budget) -> None:
    assert plan_entry(contract, _book("y", asks=asks), POLICY, budget) is None


def test_fair_value_exit_sells_only_bids_above_model_value() -> None:
    holding = Holding("n", NO, "m1", shares=20.0, cost=16.0)
    # The temperature moved toward our NO: model now values it at 0.60.
    contract = _contract("n", side=NO, p=0.60, p_lcb=0.50)
    book = _book("n", bids=((0.70, 8.0), (0.65, 5.0), (0.55, 100.0)))
    action = plan_exit(holding, contract, book, POLICY)
    assert action is not None and action.action == SELL
    assert action.shares == pytest.approx(13.0)
    assert action.limit_price == pytest.approx(0.65)
    assert action.reason.startswith("fair_value")


def test_hold_when_bid_is_below_model_value() -> None:
    holding = Holding("y", YES, "m1", shares=10.0, cost=9.0)
    book = _book("y", bids=((0.93, 100.0),))
    assert plan_exit(holding, _contract("y", p=0.97), book, POLICY) is None


def test_take_profit_sells_at_or_above_the_threshold() -> None:
    holding = Holding("y", YES, "m1", shares=10.0, cost=9.0)
    book = _book("y", bids=((0.995, 4.0), (0.98, 3.0), (0.97, 100.0)))
    action = plan_exit(holding, _contract("y", p=0.999, p_lcb=0.99), book, POLICY)
    assert action is not None and action.reason.startswith("take_profit")
    assert action.shares == pytest.approx(7.0)
    assert action.expected.fee == pytest.approx(
        4 * fee_per_share(0.995, 0.01) + 3 * fee_per_share(0.98, 0.01)
    )


@pytest.mark.parametrize(
    ("holding_shares", "bids", "sold"),
    [
        # Only 0.02 shares clear the model value: wait for depth, no dust sell.
        (1.31, ((0.79, 0.02), (0.70, 100.0)), None),
        # A partial sell above the exchange minimum and min_notional goes ahead.
        (20.0, ((0.79, 6.0), (0.70, 100.0)), 6.0),
        # The whole (small) remainder is sold even below the minimum.
        (1.31, ((0.79, 5.0),), 1.31),
    ],
)
def test_fair_value_exit_skips_dust_partial_sells(holding_shares, bids, sold) -> None:
    holding = Holding("n", NO, "m1", shares=holding_shares, cost=holding_shares * 0.8)
    contract = _contract("n", side=NO, p=0.737, p_lcb=0.69)
    action = plan_exit(holding, contract, _book("n", bids=bids), POLICY)
    if sold is None:
        assert action is None
    else:
        assert action is not None and action.shares == pytest.approx(sold)


def test_decide_event_exits_still_run_when_entries_are_paused() -> None:
    holding = Holding("y", YES, "m1", shares=10.0, cost=9.0)
    books = {"y": _book("y", bids=((0.995, 100.0),), asks=((0.996, 100.0),))}
    paused = Budget(
        equity=100.0, cash=100.0, total_exposure=9.0, event_exposure=9.0, allow_entries=False
    )
    actions = decide_event([_contract("y", p=0.999)], books, {"y": holding}, POLICY, paused)
    assert [a.action for a in actions] == [SELL]


def test_decide_event_picks_best_roi_and_never_buys_the_opposite_side() -> None:
    contracts = [
        _contract("y1", YES, p=0.95, p_lcb=0.93, market="m1"),
        _contract("n1", NO, p=0.90, p_lcb=0.88, market="m1"),
        _contract("n2", NO, p=0.99, p_lcb=0.98, market="m2"),
    ]
    books = {
        "y1": _book("y1", asks=((0.70, 100.0),)),
        "n1": _book("n1", asks=((0.60, 100.0),)),
        "n2": _book("n2", asks=((0.80, 100.0),)),
    }
    actions = decide_event(contracts, books, {}, POLICY, RICH)
    # ROI: y1 0.23/0.70, n1 0.28/0.60 (best), n2 0.18/0.80.
    assert [(a.action, a.contract.token_id) for a in actions] == [(BUY, "n1")]
    # Holding YES on m1 blocks NO on m1, and a cooldown blocks n2.
    held = {"y1": Holding("y1", YES, "m1", shares=5.0, cost=3.5)}
    actions = decide_event(contracts, books, held, POLICY, RICH, blocked_tokens=frozenset({"n2"}))
    assert [(a.action, a.contract.token_id) for a in actions] == [(BUY, "y1")]


def test_exiting_position_still_blocks_the_opposite_side() -> None:
    held = {"y1": Holding("y1", YES, "m1", shares=10.0, cost=9.0)}
    contracts = [
        _contract("y1", YES, p=0.999, p_lcb=0.99, market="m1"),
        _contract("n1", NO, p=0.99, p_lcb=0.98, market="m1"),
    ]
    books = {
        # Partial take-profit on 5 of the 10 held YES shares.
        "y1": _book("y1", bids=((0.995, 5.0),), asks=((0.996, 100.0),)),
        "n1": _book("n1", asks=((0.60, 100.0),)),
    }
    actions = decide_event(contracts, books, held, POLICY, RICH)
    assert [(a.action, a.contract.token_id) for a in actions] == [(SELL, "y1")]
