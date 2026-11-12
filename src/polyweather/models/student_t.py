"""Student-t residual distribution with an exponentially weighted bias state.

The deterministic forecast error is modelled as

    observed = forecast + bias + scale * T(df)

where ``bias`` is a recency-weighted EWMA state and ``scale`` is estimated
from all prior residuals in the group. ``T(df)`` is a standard Student-t
variate. The EWMA corrects a persistent model error without a hard regime
switch; the unweighted scale avoids making a short window overconfident.
This is a deterministic-forecast baseline, not an ensemble EMOS model.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from math import exp, isfinite, lgamma, log, log1p, sqrt

from polyweather.domain.models import Bracket, BracketKind, SettlementStatistic
from polyweather.models.baseline import ForecastSample, ResidualKey

_EPS = 3.0e-14
_FPMIN = 1.0e-300
_MAX_ITER = 200


class NoStudentTError(LookupError):
    """Raised when no fitted Student-t group matches a prediction request."""


@dataclass(frozen=True, slots=True)
class StudentTGroup:
    """Fitted location/scale parameters for one residual group."""

    bias: float
    scale: float
    df: float
    count: int


@dataclass(frozen=True, slots=True)
class StudentTResidualModel:
    groups: dict[ResidualKey, StudentTGroup]

    def select(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        model: str,
        lead_days: int,
        month: int,
    ) -> StudentTGroup:
        key = ResidualKey(station_id, statistic, model, lead_days, month)
        group = self.groups.get(key)
        if group is None:
            group = self.groups.get(
                ResidualKey(station_id, statistic, model, lead_days, None),
            )
        if group is None:
            raise NoStudentTError(
                f"no Student-t residuals for {station_id}/{statistic.value}/"
                f"{model}/lead{lead_days}/month{month}",
            )
        return group

    def bracket_probabilities(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        model: str,
        lead_days: int,
        month: int,
        forecast_f: Decimal,
        brackets: Iterable[Bracket],
    ) -> dict[str, float]:
        group = self.select(
            station_id=station_id,
            statistic=statistic,
            model=model,
            lead_days=lead_days,
            month=month,
        )
        location = float(forecast_f) + group.bias
        probabilities = {
            bracket.label: _bracket_probability(
                bracket,
                location=location,
                scale=group.scale,
                df=group.df,
            )
            for bracket in brackets
        }
        total = sum(probabilities.values())
        if total <= 0.0:
            return probabilities
        return {label: probability / total for label, probability in probabilities.items()}

    def point_forecast(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        model: str,
        lead_days: int,
        month: int,
        forecast_f: Decimal,
    ) -> Decimal:
        group = self.select(
            station_id=station_id,
            statistic=statistic,
            model=model,
            lead_days=lead_days,
            month=month,
        )
        return forecast_f + Decimal(str(group.bias))


def _bracket_probability(
    bracket: Bracket,
    *,
    location: float,
    scale: float,
    df: float,
) -> float:
    if not isfinite(location) or not isfinite(scale) or scale <= 0.0:
        raise ValueError("location and scale must be finite, with scale > 0")
    low = (
        float("-inf")
        if bracket.low is None
        else (float(bracket.low) - location) / scale
    )
    high = (
        float("inf")
        if bracket.high is None
        else (float(bracket.high) - location) / scale
    )
    if bracket.kind is BracketKind.LOWER_TAIL:
        return max(0.0, student_t_cdf(high, df))
    if bracket.kind is BracketKind.UPPER_TAIL:
        return max(0.0, 1.0 - student_t_cdf(low, df))
    return max(0.0, student_t_cdf(high, df) - student_t_cdf(low, df))


def _fit_group(
    points: Iterable[tuple[date, float]],
    *,
    as_of: date,
    df: float,
    halflife_days: float,
) -> StudentTGroup | None:
    weighted: list[tuple[float, float]] = []
    residuals: list[float] = []
    for sample_date, residual in points:
        if sample_date >= as_of:
            continue
        residuals.append(residual)
        age_days = (as_of - sample_date).days
        weight = 0.5 ** (age_days / halflife_days)
        if weight > 0.0:
            weighted.append((residual, weight))
    total_weight = sum(weight for _, weight in weighted)
    if not residuals or total_weight <= 0.0:
        return None
    bias = sum(residual * weight for residual, weight in weighted) / total_weight
    # The bias state is recency-weighted, but the scale is estimated from all
    # prior residuals so a short window cannot make the distribution overconfident.
    variance = sum((residual - bias) ** 2 for residual in residuals) / len(residuals)
    # For a t distribution with df > 2, Var = scale^2 * df / (df - 2).
    scale = sqrt(max(variance * (df - 2.0) / df, 0.0))
    if not isfinite(scale):
        return None
    return StudentTGroup(
        bias=bias,
        scale=max(scale, 0.05),
        df=df,
        count=len(residuals),
    )


def fit_student_t_residuals(
    samples: Iterable[ForecastSample],
    *,
    min_samples: int = 60,
    df: float = 5.0,
    halflife_days: float = 180.0,
    seasonal: bool = True,
    as_of: date | None = None,
) -> StudentTResidualModel:
    """Fit Student-t residual groups with month-specific then pooled fallback.

    ``as_of`` is the target date. Samples on or after it are ignored. The bias
    state receives an exponentially decaying weight with ``halflife_days``;
    the scale uses every prior residual in the group. Both are point-in-time.
    """
    if min_samples < 1:
        raise ValueError("min_samples must be positive")
    if df <= 2.0:
        raise ValueError("df must be greater than 2")
    if halflife_days <= 0.0:
        raise ValueError("halflife_days must be positive")

    sample_list = list(samples)
    if as_of is not None:
        resolved_as_of = as_of
    elif sample_list:
        resolved_as_of = max(sample.date_local for sample in sample_list) + timedelta(days=1)
    else:
        resolved_as_of = date.min
    pooled: dict[tuple[str, SettlementStatistic, str, int], list[tuple[date, float]]] = (
        defaultdict(list)
    )
    seasonal_groups: dict[
        tuple[str, SettlementStatistic, str, int, int],
        list[tuple[date, float]],
    ] = defaultdict(list)
    for sample in sample_list:
        if sample.date_local >= resolved_as_of:
            continue
        residual = float(sample.observed_f - sample.forecast_f)
        key = (sample.station_id, sample.statistic, sample.model, sample.lead_days)
        point = (sample.date_local, residual)
        pooled[key].append(point)
        if seasonal:
            seasonal_groups[(*key, sample.date_local.month)].append(point)

    groups: dict[ResidualKey, StudentTGroup] = {}
    if seasonal:
        for (station_id, statistic, model, lead, month), points in seasonal_groups.items():
            if len(points) < min_samples:
                continue
            fitted = _fit_group(
                points,
                as_of=resolved_as_of,
                df=df,
                halflife_days=halflife_days,
            )
            if fitted is not None:
                groups[ResidualKey(station_id, statistic, model, lead, month)] = fitted
    for (station_id, statistic, model, lead), points in pooled.items():
        if len(points) < min_samples:
            continue
        fitted = _fit_group(
            points,
            as_of=resolved_as_of,
            df=df,
            halflife_days=halflife_days,
        )
        if fitted is not None:
            groups[ResidualKey(station_id, statistic, model, lead, None)] = fitted
    return StudentTResidualModel(groups=groups)


def student_t_cdf(value: float, df: float) -> float:
    """Return the CDF of a standard Student-t distribution."""
    if df <= 0.0:
        raise ValueError("df must be positive")
    if value == 0.0:
        return 0.5
    x = df / (df + value * value)
    tail = 0.5 * _regularized_incomplete_beta(df / 2.0, 0.5, x)
    return 1.0 - tail if value > 0.0 else tail


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_bt = (
        lgamma(a + b)
        - lgamma(a)
        - lgamma(b)
        + a * log(x)
        + b * log1p(-x)
    )
    bt = exp(log_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _beta_continued_fraction(a, b, x) / a
    return 1.0 - bt * _beta_continued_fraction(b, a, 1.0 - x) / b


def _beta_continued_fraction(a: float, b: float, x: float) -> float:
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < _FPMIN:
        d = _FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, _MAX_ITER + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = 1.0 + aa / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = 1.0 + aa / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            break
    return h
