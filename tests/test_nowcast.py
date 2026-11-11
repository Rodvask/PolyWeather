from __future__ import annotations

from decimal import Decimal

import pytest

from polyweather.domain.models import SettlementStatistic
from polyweather.models.nowcast import nowcast_anchor


def test_high_before_late_hour_uses_forecast_when_higher() -> None:
    assert nowcast_anchor(
        SettlementStatistic.HIGHEST,
        observed_f=Decimal("70"),
        forecast_f=Decimal("75"),
        cutoff_hour=12,
    ) == Decimal("75")


def test_high_before_late_hour_keeps_observed_floor() -> None:
    assert nowcast_anchor(
        SettlementStatistic.HIGHEST,
        observed_f=Decimal("77"),
        forecast_f=Decimal("75"),
        cutoff_hour=12,
    ) == Decimal("77")


def test_high_after_late_hour_uses_observed_extreme() -> None:
    assert nowcast_anchor(
        SettlementStatistic.HIGHEST,
        observed_f=Decimal("70"),
        forecast_f=Decimal("80"),
        cutoff_hour=15,
    ) == Decimal("70")


def test_low_always_uses_observed_extreme() -> None:
    assert nowcast_anchor(
        SettlementStatistic.LOWEST,
        observed_f=Decimal("55"),
        forecast_f=Decimal("40"),
        cutoff_hour=12,
    ) == Decimal("55")


def test_anchor_validates_hours_and_types() -> None:
    with pytest.raises(ValueError):
        nowcast_anchor(
            SettlementStatistic.HIGHEST,
            observed_f=Decimal("70"),
            forecast_f=Decimal("75"),
            cutoff_hour=24,
        )
    with pytest.raises(ValueError):
        nowcast_anchor(
            SettlementStatistic.HIGHEST,
            observed_f=Decimal("70"),
            forecast_f=Decimal("75"),
            cutoff_hour=12,
            late_high_hour=-1,
        )
    with pytest.raises(TypeError):
        nowcast_anchor(  # type: ignore[arg-type]
            SettlementStatistic.HIGHEST,
            observed_f=70,  # type: ignore[arg-type]
            forecast_f=Decimal("75"),
            cutoff_hour=12,
        )
