from __future__ import annotations

from collections import Counter

import pytest

from polyweather.engine.model import RiseEstimate


def _estimate(counts: dict[int, int]) -> RiseEstimate:
    return RiseEstimate(n=sum(counts.values()), counts=Counter(counts), conditioned_on_gap=True)


def test_quantile_is_the_smallest_rise_covering_the_share() -> None:
    estimate = _estimate({4: 5, 0: 50, 2: 15, 1: 30})

    assert estimate.quantile(0.1) == 0
    # Exactly half of the analogs did not rise: the median is still 0.
    assert estimate.quantile(0.5) == 0
    assert estimate.quantile(0.51) == 1
    assert estimate.quantile(0.9) == 2
    assert estimate.quantile(0.96) == 4
    assert estimate.quantile(1.0) == 4


def test_quantiles_never_decrease() -> None:
    estimate = _estimate({0: 3, 1: 7, 3: 1, 6: 2})
    values = [estimate.quantile(q / 20) for q in range(21)]
    assert values == sorted(values)


@pytest.mark.parametrize("q", [-0.01, 1.01])
def test_quantile_rejects_shares_outside_unit_interval(q: float) -> None:
    with pytest.raises(ValueError):
        _estimate({0: 1}).quantile(q)
