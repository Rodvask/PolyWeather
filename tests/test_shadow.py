from __future__ import annotations

import pytest

from polyweather.domain.shadow import settled_won, shadow_pnl, valid_group_outcomes


def test_shadow_pnl_uses_full_payout_and_costs() -> None:
    assert (
        shadow_pnl(
            shares=50.0,
            notional=3.0,
            fee=0.141,
            won=True,
        )
        == 46.859
    )
    assert (
        shadow_pnl(
            shares=50.0,
            notional=3.0,
            fee=0.141,
            won=False,
        )
        == -3.141
    )


def test_settled_won_flips_the_no_side() -> None:
    """A NO buy wins exactly when its bracket does not settle."""
    assert settled_won(bracket_won=True, side="YES") is True
    assert settled_won(bracket_won=False, side="YES") is False
    assert settled_won(bracket_won=True, side="NO") is False
    assert settled_won(bracket_won=False, side="NO") is True


def test_settled_won_rejects_an_unknown_side() -> None:
    with pytest.raises(ValueError, match="side"):
        settled_won(bracket_won=True, side="SELL")


def test_no_side_pnl_is_the_mirror_position() -> None:
    # 100 NO shares bought at 0.30 with a 1.05 fee pay 100 when the bracket
    # loses and nothing when it wins.
    assert (
        shadow_pnl(
            shares=100.0,
            notional=30.0,
            fee=1.05,
            won=settled_won(bracket_won=False, side="NO"),
        )
        == 68.95
    )
    assert (
        shadow_pnl(
            shares=100.0,
            notional=30.0,
            fee=1.05,
            won=settled_won(bracket_won=True, side="NO"),
        )
        == -31.05
    )


def test_valid_group_outcomes_requires_exactly_one_winner() -> None:
    assert valid_group_outcomes([(1, True), (2, False), (3, False)]) == {
        1: True,
        2: False,
        3: False,
    }
    assert valid_group_outcomes([(1, False), (2, False)]) is None
    assert valid_group_outcomes([(1, True), (2, True)]) is None
    assert valid_group_outcomes([]) is None
