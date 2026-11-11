from __future__ import annotations

from polyweather.domain.shadow import shadow_pnl, valid_group_outcomes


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


def test_valid_group_outcomes_requires_exactly_one_winner() -> None:
    assert valid_group_outcomes([(1, True), (2, False), (3, False)]) == {
        1: True,
        2: False,
        3: False,
    }
    assert valid_group_outcomes([(1, False), (2, False)]) is None
    assert valid_group_outcomes([(1, True), (2, True)]) is None
    assert valid_group_outcomes([]) is None
