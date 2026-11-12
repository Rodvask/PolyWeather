from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from polyweather.domain.models import SettlementStatistic
from polyweather.models.baseline import ForecastSample
from polyweather.models.evaluation import local_ladder
from polyweather.models.student_t import (
    NoStudentTError,
    fit_student_t_residuals,
    student_t_cdf,
)


def _sample(
    day: int,
    residual: Decimal,
    *,
    station: str = "polymarket_global:KLAX",
) -> ForecastSample:
    return ForecastSample(
        station_id=station,
        date_local=date(2025, 1, day),
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        forecast_f=Decimal("70"),
        observed_f=Decimal("70") + residual,
    )


def test_student_t_cdf_matches_known_quantiles() -> None:
    assert student_t_cdf(0.0, 5.0) == 0.5
    assert student_t_cdf(2.015048373, 5.0) == pytest.approx(0.95, abs=1e-8)
    assert student_t_cdf(2.570581836, 5.0) == pytest.approx(0.975, abs=1e-8)
    assert student_t_cdf(-2.015048373, 5.0) == pytest.approx(0.05, abs=1e-8)


def test_student_t_probabilities_are_a_distribution() -> None:
    samples = [_sample(day, Decimal("1")) for day in range(1, 21)]
    model = fit_student_t_residuals(
        samples,
        min_samples=5,
        df=5.0,
        halflife_days=30.0,
        seasonal=False,
        as_of=date(2025, 1, 21),
    )
    brackets = local_ladder(70)
    probabilities = model.bracket_probabilities(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=brackets,
    )
    assert set(probabilities) == {bracket.label for bracket in brackets}
    assert all(0.0 <= probability <= 1.0 for probability in probabilities.values())
    assert sum(probabilities.values()) == pytest.approx(1.0)
    assert probabilities["71-72"] == max(probabilities.values())


def test_student_t_bias_is_recency_weighted_and_ignores_future() -> None:
    samples = [
        _sample(1, Decimal("-20")),
        _sample(20, Decimal("2")),
        _sample(21, Decimal("100")),
    ]
    model = fit_student_t_residuals(
        samples,
        min_samples=2,
        df=5.0,
        halflife_days=1.0,
        seasonal=False,
        as_of=date(2025, 1, 21),
    )
    group = model.select(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
    )
    assert group.bias == pytest.approx(2.0, abs=0.01)
    assert group.count == 2
    assert float(
        model.point_forecast(
            station_id="polymarket_global:KLAX",
            statistic=SettlementStatistic.HIGHEST,
            model="gfs_seamless",
            lead_days=1,
            month=1,
            forecast_f=Decimal("70"),
        ),
    ) == pytest.approx(72.0, abs=0.01)


def test_student_t_scale_uses_all_prior_residuals() -> None:
    samples = [
        _sample(1, Decimal("100")),
        _sample(2, Decimal("0")),
        _sample(3, Decimal("0")),
    ]
    model = fit_student_t_residuals(
        samples,
        min_samples=3,
        df=5.0,
        halflife_days=1.0,
        seasonal=False,
        as_of=date(2025, 1, 4),
    )
    group = model.select(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
    )
    # Recency-weighted scale would be ~27; the all-residual scale is ~39.
    assert group.scale > 35.0


def test_student_t_missing_group_raises() -> None:
    model = fit_student_t_residuals([], min_samples=1)
    with pytest.raises(NoStudentTError):
        model.select(
            station_id="polymarket_global:KLAX",
            statistic=SettlementStatistic.HIGHEST,
            model="gfs_seamless",
            lead_days=1,
            month=1,
        )
