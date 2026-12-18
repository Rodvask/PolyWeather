from __future__ import annotations

import pytest

from polyweather.engine.runner import _sell_proceeds


def test_sell_proceeds_use_the_exact_fill() -> None:
    sold, proceeds = _sell_proceeds(10.0, 0.50, 0.05, 10.0)
    assert sold == 10.0
    assert proceeds == pytest.approx(4.95)


def test_sell_proceeds_clamp_overfill_and_allocate_fee() -> None:
    # The exchange reported 12 shares but the local position held only 10:
    # book proceeds and fee for 10, not 12.
    sold, proceeds = _sell_proceeds(12.0, 0.50, 0.12, 10.0)
    assert sold == 10.0
    assert proceeds == pytest.approx(10.0 * 0.50 - 0.10)
