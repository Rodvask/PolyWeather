from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.models import Bracket, SettlementStatistic, Unit
from polyweather.models.baseline import (
    EmpiricalResidualModel,
    ForecastSample,
    NoClimatologyError,
    NoResidualsError,
    brier_score,
    expected_calibration_error,
    fit_climatology,
    fit_residuals,
    log_loss,
)


def _samples() -> list[ForecastSample]:
    samples: list[ForecastSample] = []
    residuals = (-Decimal("2"), Decimal("0"), Decimal("2"))
    for month in (1, 2):
        for index, residual in enumerate(residuals):
            samples.append(
                ForecastSample(
                    station_id="polymarket_global:KLAX",
                    date_local=date(2025, month, 1 + index),
                    statistic=SettlementStatistic.HIGHEST,
                    model="gfs_seamless",
                    lead_days=1,
                    forecast_f=Decimal("70"),
                    observed_f=Decimal("70") + residual,
                )
            )
    return samples


def test_bracket_probabilities_from_residuals() -> None:
    model = fit_residuals(_samples(), min_samples=3)
    brackets = [
        parse_bracket_label(label, default_unit=Unit.F) for label in ("68-69", "70-71", "72-73")
    ]
    probabilities = model.bracket_probabilities(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=brackets,
    )
    assert probabilities == {"68-69": 1 / 3, "70-71": 1 / 3, "72-73": 1 / 3}
    assert brier_score(probabilities, "70-71") == pytest.approx(2 / 3)

    smoothed = model.bracket_probabilities(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=[
            *brackets,
            parse_bracket_label("74-75", default_unit=Unit.F),
        ],
        smoothing=1.0,
    )
    assert sum(smoothed.values()) == pytest.approx(1.0)
    assert smoothed["74-75"] == pytest.approx(1 / 7)
    assert smoothed["68-69"] == pytest.approx(2 / 7)


def test_bracket_probabilities_with_lcb() -> None:
    model = fit_residuals(_samples(), min_samples=3)
    brackets = [
        parse_bracket_label(label, default_unit=Unit.F) for label in ("68-69", "70-71", "72-73")
    ]
    estimates = model.bracket_probabilities_with_lcb(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=brackets,
    )
    assert sum(probability for probability, _ in estimates.values()) == pytest.approx(1.0)
    for probability, lower in estimates.values():
        assert 0.0 <= lower <= probability <= 1.0


def test_pooled_fallback_for_unseen_month() -> None:
    model = fit_residuals(_samples(), min_samples=3)
    group = model.select(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=3,
    )
    assert group.count == 6


def test_missing_group_raises() -> None:
    model = fit_residuals(_samples(), min_samples=3)
    with pytest.raises(NoResidualsError):
        model.select(
            station_id="polymarket_global:KSEA",
            statistic=SettlementStatistic.HIGHEST,
            model="gfs_seamless",
            lead_days=1,
            month=1,
        )


def test_fit_requires_enough_samples() -> None:
    model = fit_residuals(_samples()[:2], min_samples=3)
    assert model == EmpiricalResidualModel(groups={})


def test_climatology_monthly_and_pooled() -> None:
    model = fit_climatology(_samples(), min_samples=3)
    brackets = [
        parse_bracket_label(label, default_unit=Unit.F) for label in ("68-69", "70-71", "72-73")
    ]
    probabilities = model.bracket_probabilities(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        month=1,
        brackets=brackets,
    )
    assert probabilities == {"68-69": 1 / 3, "70-71": 1 / 3, "72-73": 1 / 3}

    sparse = fit_climatology(_samples(), min_samples=4)
    assert (
        len(
            sparse.select(
                station_id="polymarket_global:KLAX",
                statistic=SettlementStatistic.HIGHEST,
                month=1,
            ),
        )
        == 6
    )

    empty = fit_climatology(_samples(), min_samples=7)
    with pytest.raises(NoClimatologyError):
        empty.select(
            station_id="polymarket_global:KLAX",
            statistic=SettlementStatistic.HIGHEST,
            month=1,
        )


def test_log_loss_and_calibration_error() -> None:
    probabilities = {"a": 0.8, "b": 0.2}
    assert log_loss(probabilities, "a") == pytest.approx(0.2231435513)
    assert log_loss(probabilities, "b") == pytest.approx(1.6094379124)
    assert expected_calibration_error([(0.0, False), (1.0, True)]) == 0.0
    assert expected_calibration_error([(0.0, True), (1.0, False)]) == 1.0


def test_point_forecast_uses_median_residual() -> None:
    model = fit_residuals(_samples(), min_samples=3)
    assert model.point_forecast(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
    ) == Decimal("70")


def _ladder_model() -> EmpiricalResidualModel:
    return fit_residuals(_samples(), min_samples=3)


def _ladder_brackets() -> list[Bracket]:
    return [
        parse_bracket_label(label, default_unit=Unit.F)
        for label in ("68-69", "70-71", "72-73", "74-75")
    ]


def _probabilities(model: EmpiricalResidualModel, **kwargs: object) -> dict[str, float]:
    return model.bracket_probabilities(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=_ladder_brackets(),
        **kwargs,  # type: ignore[arg-type]
    )


def test_ladder_floor_floors_zero_support_without_a_pseudo_count() -> None:
    probabilities = _probabilities(_ladder_model(), ladder_floor=0.001)
    # Three of four brackets carry one of the three residuals; the fourth has none.
    assert probabilities["74-75"] == pytest.approx(0.001 / 1.001)
    assert probabilities["68-69"] == pytest.approx((1 / 3) / 1.001)
    assert sum(probabilities.values()) == pytest.approx(1.0)
    # A Laplace pseudo-count would report (1+1)/(3+4) for the supported bracket.
    assert probabilities["68-69"] != pytest.approx(2 / 7)


@pytest.mark.parametrize("ladder_floor", [0.0, -0.001, 0.25, 1.0])
def test_ladder_floor_rejects_values_outside_its_bound(ladder_floor: float) -> None:
    with pytest.raises(ValueError, match="ladder_floor"):
        _probabilities(_ladder_model(), ladder_floor=ladder_floor)


def test_ladder_floor_rejects_smoothing() -> None:
    with pytest.raises(ValueError, match="ladder_floor cannot be combined with smoothing"):
        _probabilities(_ladder_model(), smoothing=1.0, ladder_floor=0.001)


def test_ladder_floor_applies_to_bounded_ladders() -> None:
    model = _ladder_model()
    bounds = model.bracket_probabilities_with_bounds(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=_ladder_brackets(),
        ladder_floor=0.001,
    )
    assert bounds["74-75"][0] == pytest.approx(0.001 / 1.001)
    # The Wilson bounds stay on the raw count, so a zero-support bracket keeps 0.
    assert bounds["74-75"][1] == 0.0
    assert sum(probability for probability, _, _ in bounds.values()) == pytest.approx(1.0)

    estimates = model.bracket_probabilities_with_lcb(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=_ladder_brackets(),
        ladder_floor=0.001,
    )
    assert estimates["74-75"][0] == pytest.approx(0.001 / 1.001)
    assert estimates["74-75"][1] == 0.0


def test_default_ladder_is_unchanged_by_the_ladder_floor_option() -> None:
    """Pin the pre-change ladder so the floor option cannot move the default path."""
    model = _ladder_model()
    plain = {"68-69": 1 / 3, "70-71": 1 / 3, "72-73": 1 / 3, "74-75": 0.0}
    smoothed = {"68-69": 2 / 7, "70-71": 2 / 7, "72-73": 2 / 7, "74-75": 1 / 7}
    lower = 0.07826572633372847
    upper = 0.7464661317187757

    assert _probabilities(model) == plain
    assert _probabilities(model, ladder_floor=None) == plain
    assert _probabilities(model, smoothing=1.0) == smoothed
    assert model.bracket_probabilities_with_lcb(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=_ladder_brackets(),
    ) == {
        "68-69": (1 / 3, lower),
        "70-71": (1 / 3, lower),
        "72-73": (1 / 3, lower),
        "74-75": (0.0, 0.0),
    }
    assert model.bracket_probabilities_with_bounds(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=_ladder_brackets(),
    ) == {
        "68-69": (1 / 3, lower, upper),
        "70-71": (1 / 3, lower, upper),
        "72-73": (1 / 3, lower, upper),
        "74-75": (0.0, 0.0, 0.47419557415751257),
    }


def test_bracket_probabilities_with_bounds_enclose_point() -> None:
    model = fit_residuals(_samples(), min_samples=3)
    brackets = [
        parse_bracket_label(label, default_unit=Unit.F) for label in ("68-69", "70-71", "72-73")
    ]
    estimates = model.bracket_probabilities_with_bounds(
        station_id="polymarket_global:KLAX",
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        month=1,
        forecast_f=Decimal("70"),
        brackets=brackets,
    )
    assert sum(probability for probability, _, _ in estimates.values()) == pytest.approx(1.0)
    for probability, lower, upper in estimates.values():
        assert 0.0 <= lower <= probability <= upper <= 1.0
