"""Bias-corrected empirical residual baseline.

This is deliberately dependency-free. Deterministic previous-run forecasts give
one point per station/day; the historical error distribution gives a
distribution around that point. It is a strong baseline before adding
ensembles, EMOS, or gradient boosting, and it keeps the evaluation honest.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import median

from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket, SettlementStatistic
from polyweather.models.confidence import wilson_lower_bound, wilson_upper_bound


@dataclass(frozen=True, slots=True)
class ForecastSample:
    station_id: str
    date_local: date
    statistic: SettlementStatistic
    model: str
    lead_days: int
    forecast_f: Decimal
    observed_f: Decimal


@dataclass(frozen=True, slots=True)
class ResidualKey:
    station_id: str
    statistic: SettlementStatistic
    model: str
    lead_days: int
    month: int | None


@dataclass(frozen=True, slots=True)
class ResidualGroup:
    residuals: tuple[Decimal, ...]
    bias: Decimal

    @property
    def count(self) -> int:
        return len(self.residuals)

    def distribution(self, forecast_f: Decimal) -> tuple[Decimal, ...]:
        return tuple(sorted(forecast_f + residual for residual in self.residuals))

    def point_forecast(self, forecast_f: Decimal) -> Decimal:
        """Return the median of the empirical distribution."""
        return forecast_f + self.bias


class NoResidualsError(LookupError):
    """Raised when no fitted residual group matches a prediction request."""


@dataclass(frozen=True, slots=True)
class EmpiricalResidualModel:
    groups: dict[ResidualKey, ResidualGroup]

    def select(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        model: str,
        lead_days: int,
        month: int,
    ) -> ResidualGroup:
        keys = (
            ResidualKey(station_id, statistic, model, lead_days, month),
            ResidualKey(station_id, statistic, model, lead_days, None),
        )
        for key in keys:
            group = self.groups.get(key)
            if group is not None:
                return group
        raise NoResidualsError(
            f"no residuals for {station_id} {statistic.value} {model} lead={lead_days} "
            f"month={month}",
        )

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
        smoothing: float = 0.0,
        ladder_floor: float | None = None,
    ) -> dict[str, float]:
        """Return the empirical ladder.

        ``smoothing`` is a Laplace pseudo-count. ``ladder_floor`` instead
        replaces the pseudo-count with a per-bracket probability floor
        (``max(count / N, floor)`` renormalized) and must be used alone.
        """
        group = self.select(
            station_id=station_id,
            statistic=statistic,
            model=model,
            lead_days=lead_days,
            month=month,
        )
        values = group.distribution(forecast_f)
        return _probabilities_from_values(
            values,
            brackets,
            smoothing=smoothing,
            ladder_floor=ladder_floor,
        )

    def bracket_counts(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        model: str,
        lead_days: int,
        month: int,
        forecast_f: Decimal,
        brackets: Iterable[Bracket],
    ) -> dict[str, int]:
        group = self.select(
            station_id=station_id,
            statistic=statistic,
            model=model,
            lead_days=lead_days,
            month=month,
        )
        return _counts_from_values(group.distribution(forecast_f), brackets)

    def bracket_probabilities_with_lcb(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        model: str,
        lead_days: int,
        month: int,
        forecast_f: Decimal,
        brackets: Iterable[Bracket],
        confidence: float = 0.95,
        ladder_floor: float | None = None,
    ) -> dict[str, tuple[float, float]]:
        """Return ``(probability, lower confidence bound)`` per bracket.

        The Wilson bound stays on the raw count, so ``ladder_floor`` only
        moves the reported probability.
        """
        if not 0.0 < confidence < 1.0:
            raise ValueError("confidence must be in (0, 1)")
        group = self.select(
            station_id=station_id,
            statistic=statistic,
            model=model,
            lead_days=lead_days,
            month=month,
        )
        values = group.distribution(forecast_f)
        counts = _counts_from_values(values, brackets)
        total = len(values)
        if total == 0:
            return {}
        probabilities = _probabilities_from_counts(
            counts,
            total,
            ladder_floor=ladder_floor,
        )
        return {
            label: (
                probabilities[label],
                wilson_lower_bound(count, total, confidence=confidence),
            )
            for label, count in counts.items()
        }

    def bracket_probabilities_with_bounds(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        model: str,
        lead_days: int,
        month: int,
        forecast_f: Decimal,
        brackets: Iterable[Bracket],
        confidence: float = 0.95,
        ladder_floor: float | None = None,
    ) -> dict[str, tuple[float, float, float]]:
        """Return ``(probability, lower bound, upper bound)`` per bracket.

        The Wilson bounds stay on the raw count, so ``ladder_floor`` only
        moves the reported probability.
        """
        if not 0.0 < confidence < 1.0:
            raise ValueError("confidence must be in (0, 1)")
        group = self.select(
            station_id=station_id,
            statistic=statistic,
            model=model,
            lead_days=lead_days,
            month=month,
        )
        values = group.distribution(forecast_f)
        counts = _counts_from_values(values, brackets)
        total = len(values)
        if total == 0:
            return {}
        probabilities = _probabilities_from_counts(
            counts,
            total,
            ladder_floor=ladder_floor,
        )
        return {
            label: (
                probabilities[label],
                wilson_lower_bound(count, total, confidence=confidence),
                wilson_upper_bound(count, total, confidence=confidence),
            )
            for label, count in counts.items()
        }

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
        return group.point_forecast(forecast_f)


def _counts_from_values(
    values: Iterable[Decimal],
    brackets: Iterable[Bracket],
) -> dict[str, int]:
    bracket_list = tuple(brackets)
    values = tuple(values)
    counts = {bracket.label: 0 for bracket in bracket_list}
    if not values or not bracket_list:
        return counts
    for value in values:
        for bracket in bracket_list:
            if bracket_contains(bracket, value):
                counts[bracket.label] += 1
                break
    return counts


def _validate_ladder_floor(ladder_floor: float, bracket_count: int) -> None:
    """Reject a floor that is zero, negative, or at/above a uniform ladder."""
    if not 0.0 < ladder_floor < 1.0 / bracket_count:
        raise ValueError(
            f"ladder_floor must be in (0, 1/{bracket_count}) for "
            f"{bracket_count} brackets, got {ladder_floor}",
        )


def _probabilities_from_counts(
    counts: Mapping[str, int],
    total: int,
    *,
    smoothing: float = 0.0,
    ladder_floor: float | None = None,
) -> dict[str, float]:
    if ladder_floor is not None and smoothing > 0.0:
        raise ValueError("ladder_floor cannot be combined with smoothing > 0")
    if smoothing < 0.0:
        raise ValueError("smoothing must be non-negative")
    if not counts or total == 0:
        return {}
    if ladder_floor is None:
        denominator = total + smoothing * len(counts)
        return {label: (count + smoothing) / denominator for label, count in counts.items()}
    _validate_ladder_floor(ladder_floor, len(counts))
    floored = {label: max(count / total, ladder_floor) for label, count in counts.items()}
    denominator = sum(floored.values())
    return {label: probability / denominator for label, probability in floored.items()}


def _probabilities_from_values(
    values: Iterable[Decimal],
    brackets: Iterable[Bracket],
    *,
    smoothing: float = 0.0,
    ladder_floor: float | None = None,
) -> dict[str, float]:
    values = tuple(values)
    counts = _counts_from_values(values, brackets)
    return _probabilities_from_counts(
        counts,
        len(values),
        smoothing=smoothing,
        ladder_floor=ladder_floor,
    )


def fit_residuals(
    samples: Iterable[ForecastSample],
    *,
    min_samples: int = 30,
    seasonal: bool = True,
) -> EmpiricalResidualModel:
    """Fit empirical residuals with a month-specific then pooled fallback."""
    if min_samples < 1:
        raise ValueError("min_samples must be positive")
    pooled: dict[tuple[str, SettlementStatistic, str, int], list[Decimal]] = defaultdict(list)
    seasonal_groups: dict[
        tuple[str, SettlementStatistic, str, int, int],
        list[Decimal],
    ] = defaultdict(list)
    for sample in samples:
        residual = sample.observed_f - sample.forecast_f
        key = (sample.station_id, sample.statistic, sample.model, sample.lead_days)
        pooled[key].append(residual)
        if seasonal:
            seasonal_groups[(*key, sample.date_local.month)].append(residual)

    groups: dict[ResidualKey, ResidualGroup] = {}
    if seasonal:
        for (station_id, statistic, model, lead, month), values in seasonal_groups.items():
            if len(values) >= min_samples:
                residuals = tuple(values)
                groups[ResidualKey(station_id, statistic, model, lead, month)] = ResidualGroup(
                    residuals=residuals,
                    bias=median(residuals),
                )
    for (station_id, statistic, model, lead), values in pooled.items():
        if len(values) >= min_samples:
            residuals = tuple(values)
            groups[ResidualKey(station_id, statistic, model, lead, None)] = ResidualGroup(
                residuals=residuals,
                bias=median(residuals),
            )
    return EmpiricalResidualModel(groups=groups)


def brier_score(probabilities: dict[str, float], outcome_label: str) -> float:
    """Multiclass Brier score for one event (lower is better)."""
    if outcome_label not in probabilities:
        raise ValueError(f"outcome {outcome_label!r} is not in the probability set")
    return sum(
        (probability - (1.0 if label == outcome_label else 0.0)) ** 2
        for label, probability in probabilities.items()
    )


class NoClimatologyError(LookupError):
    """Raised when no climatology group matches a prediction request."""


@dataclass(frozen=True, slots=True)
class ClimatologyModel:
    """Empirical settlement distribution by station, statistic and month."""

    monthly: dict[tuple[str, SettlementStatistic, int], tuple[Decimal, ...]]
    pooled: dict[tuple[str, SettlementStatistic], tuple[Decimal, ...]]

    def select(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        month: int,
    ) -> tuple[Decimal, ...]:
        values = self.monthly.get((station_id, statistic, month))
        if values:
            return values
        values = self.pooled.get((station_id, statistic))
        if values:
            return values
        raise NoClimatologyError(
            f"no climatology for {station_id} {statistic.value} month={month}",
        )

    def bracket_probabilities(
        self,
        *,
        station_id: str,
        statistic: SettlementStatistic,
        month: int,
        brackets: Iterable[Bracket],
    ) -> dict[str, float]:
        return _probabilities_from_values(
            self.select(station_id=station_id, statistic=statistic, month=month),
            brackets,
        )


def fit_climatology(
    samples: Iterable[ForecastSample],
    *,
    min_samples: int = 30,
) -> ClimatologyModel:
    """Fit monthly then pooled observed-value climatology."""
    if min_samples < 1:
        raise ValueError("min_samples must be positive")
    monthly: dict[tuple[str, SettlementStatistic, int], list[Decimal]] = defaultdict(list)
    pooled: dict[tuple[str, SettlementStatistic], list[Decimal]] = defaultdict(list)
    for sample in samples:
        monthly[(sample.station_id, sample.statistic, sample.date_local.month)].append(
            sample.observed_f,
        )
        pooled[(sample.station_id, sample.statistic)].append(sample.observed_f)
    return ClimatologyModel(
        monthly={
            key: tuple(values) for key, values in monthly.items() if len(values) >= min_samples
        },
        pooled={key: tuple(values) for key, values in pooled.items() if len(values) >= min_samples},
    )


def log_loss(
    probabilities: Mapping[str, float],
    outcome_label: str,
    *,
    epsilon: float = 1e-12,
) -> float:
    """Multiclass log loss for one event, clipped at ``epsilon``."""
    if outcome_label not in probabilities:
        raise ValueError(f"outcome {outcome_label!r} is not in the probability set")
    if not 0 < epsilon < 1:
        raise ValueError("epsilon must be in (0, 1)")
    return -math.log(max(float(probabilities[outcome_label]), epsilon))


def expected_calibration_error(
    pairs: Iterable[tuple[float, bool]],
    *,
    bins: int = 10,
) -> float:
    """Binary ECE over bracket-level probability/outcome pairs."""
    if bins < 1:
        raise ValueError("bins must be positive")
    items = list(pairs)
    if not items:
        return float("nan")
    bin_counts = [0] * bins
    bin_probabilities = [0.0] * bins
    bin_outcomes = [0] * bins
    for probability, outcome in items:
        if not 0.0 <= probability <= 1.0:
            raise ValueError(f"probability out of range: {probability}")
        index = min(int(probability * bins), bins - 1)
        bin_counts[index] += 1
        bin_probabilities[index] += probability
        bin_outcomes[index] += int(outcome)
    total = len(items)
    return sum(
        (count / total) * abs(probabilities / count - outcomes / count)
        for count, probabilities, outcomes in zip(
            bin_counts,
            bin_probabilities,
            bin_outcomes,
            strict=True,
        )
        if count
    )
