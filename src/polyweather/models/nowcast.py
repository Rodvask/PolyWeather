"""Point-in-time nowcast anchors built from the day's observations so far.

A daily high is bounded below by the maximum already observed; a daily low is
bounded above by the minimum already observed. Those bounds are very strong
late in the local day. Before the afternoon they can still be far from the
final extreme, so the forecast is used as a second opinion for the high.
"""

from __future__ import annotations

from decimal import Decimal

from polyweather.domain.models import SettlementStatistic

# After this local hour the observed high is a better anchor than the forecast
# in the historical record; before it, the forecast still adds information.
DEFAULT_LATE_HIGH_HOUR = 15


def nowcast_anchor(
    statistic: SettlementStatistic,
    *,
    observed_f: Decimal,
    forecast_f: Decimal,
    cutoff_hour: int,
    late_high_hour: int = DEFAULT_LATE_HIGH_HOUR,
) -> Decimal:
    """Return the point anchor for a day's extreme at a local cutoff hour.

    ``observed_f`` is the settlement statistic over reports available at the
    cutoff, not the final outcome. For the high, before ``late_high_hour`` the
    anchor is the larger of the observed high and the forecast. For the low,
    and for the high after ``late_high_hour``, the observed extreme is used.
    """
    if not 0 <= cutoff_hour <= 23:
        raise ValueError("cutoff_hour must be in 0..23")
    if not 0 <= late_high_hour <= 23:
        raise ValueError("late_high_hour must be in 0..23")
    if not isinstance(observed_f, Decimal) or not isinstance(forecast_f, Decimal):
        raise TypeError("observed_f and forecast_f must be Decimal")

    if statistic is SettlementStatistic.HIGHEST and cutoff_hour < late_high_hour:
        return max(observed_f, forecast_f)
    return observed_f
