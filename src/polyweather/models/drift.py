"""Two-window drift detector for forecast residuals.

The detector answers a narrow operational question: did recent absolute error
or bias move materially versus the preceding reference window? It does not
claim causality and it does not promote models. The caller maps the result to
a risk multiplier. Missing or thin evidence fails closed at a configurable
0.0 multiplier by default; it never grants full size without evidence.

``error_f`` is forecast minus observed, in degrees Fahrenheit.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite, sqrt


@dataclass(frozen=True, slots=True)
class ResidualPoint:
    date_local: date
    error_f: float


@dataclass(frozen=True, slots=True)
class WindowStats:
    n: int
    mae: float
    bias: float
    rmse: float


@dataclass(frozen=True, slots=True)
class DriftResult:
    status: str
    risk_multiplier: float
    reason: str
    recent: WindowStats
    reference: WindowStats
    mae_ratio: float | None
    mae_delta_f: float | None
    bias_shift_f: float | None
    bias_worsening_f: float | None


def _stats(points: Iterable[ResidualPoint]) -> WindowStats:
    values = [point.error_f for point in points]
    if not values:
        return WindowStats(n=0, mae=0.0, bias=0.0, rmse=0.0)
    n = len(values)
    return WindowStats(
        n=n,
        mae=sum(abs(value) for value in values) / n,
        bias=sum(values) / n,
        rmse=sqrt(sum(value * value for value in values) / n),
    )


def detect_residual_drift(
    points: Iterable[ResidualPoint],
    *,
    end_date: date | None = None,
    recent_days: int = 14,
    reference_days: int = 28,
    min_samples: int = 5,
    warning_mae_ratio: float = 1.25,
    severe_mae_ratio: float = 1.50,
    warning_mae_delta_f: float = 0.75,
    severe_mae_delta_f: float = 1.50,
    warning_bias_worsening_f: float = 3.0,
    severe_bias_worsening_f: float = 6.0,
    insufficient_multiplier: float = 0.0,
) -> DriftResult:
    """Compare recent residuals against the immediately preceding window.

    Duplicate dates are collapsed to the last observation, so a rerun or a
    duplicate backfill row cannot overweight a day. Both windows need
    ``min_samples`` days; otherwise the result is ``insufficient`` and the
    risk multiplier is ``insufficient_multiplier`` (default 0.0, fail closed).
    ``warning`` halves risk; ``drift`` sets it to zero.
    """
    if recent_days < 1 or reference_days < 1:
        raise ValueError("window lengths must be positive")
    if min_samples < 1:
        raise ValueError("min_samples must be positive")
    if not 0.0 < warning_mae_ratio < severe_mae_ratio:
        raise ValueError("MAE ratios must satisfy 0 < warning < severe")
    if not 0.0 < warning_mae_delta_f < severe_mae_delta_f:
        raise ValueError("MAE deltas must satisfy 0 < warning < severe")
    if not 0.0 < warning_bias_worsening_f < severe_bias_worsening_f:
        raise ValueError("bias worsening must satisfy 0 < warning < severe")
    if not 0.0 <= insufficient_multiplier <= 1.0:
        raise ValueError("insufficient_multiplier must be in [0, 1]")

    by_date: dict[date, float] = {}
    for point in points:
        if not isfinite(point.error_f):
            continue
        by_date[point.date_local] = point.error_f
    if not by_date:
        empty = _stats(())
        return DriftResult(
            status="insufficient",
            risk_multiplier=insufficient_multiplier,
            reason="no_residuals",
            recent=empty,
            reference=empty,
            mae_ratio=None,
            mae_delta_f=None,
            bias_shift_f=None,
            bias_worsening_f=None,
        )

    last = end_date or max(by_date)
    reference_end = last - timedelta(days=recent_days)
    reference_start = reference_end - timedelta(days=reference_days - 1)
    recent_start = reference_end + timedelta(days=1)
    recent_points = [
        ResidualPoint(day, error) for day, error in by_date.items() if recent_start <= day <= last
    ]
    reference_points = [
        ResidualPoint(day, error)
        for day, error in by_date.items()
        if reference_start <= day <= reference_end
    ]
    recent = _stats(recent_points)
    reference = _stats(reference_points)
    if recent.n < min_samples or reference.n < min_samples:
        return DriftResult(
            status="insufficient",
            risk_multiplier=insufficient_multiplier,
            reason=(
                f"insufficient_samples recent={recent.n} reference={reference.n} min={min_samples}"
            ),
            recent=recent,
            reference=reference,
            mae_ratio=None,
            mae_delta_f=None,
            bias_shift_f=None,
            bias_worsening_f=None,
        )

    mae_ratio = recent.mae / reference.mae if reference.mae > 1e-12 else None
    mae_delta = recent.mae - reference.mae
    bias_shift = abs(recent.bias - reference.bias)
    # A shift toward zero is an improvement, not a risk signal. Page-Hinkley
    # can detect either direction; for sizing we only act on worsening bias.
    bias_worsening = max(0.0, abs(recent.bias) - abs(reference.bias))
    severe = (
        mae_delta >= severe_mae_delta_f and mae_ratio is not None and mae_ratio >= severe_mae_ratio
    ) or bias_worsening >= severe_bias_worsening_f
    warning = (
        mae_delta >= warning_mae_delta_f
        and mae_ratio is not None
        and mae_ratio >= warning_mae_ratio
    ) or bias_worsening >= warning_bias_worsening_f
    if severe:
        status = "drift"
        multiplier = 0.0
    elif warning:
        status = "warning"
        multiplier = 0.5
    else:
        status = "ok"
        multiplier = 1.0
    ratio_text = "none" if mae_ratio is None else f"{mae_ratio:.3f}"
    return DriftResult(
        status=status,
        risk_multiplier=multiplier,
        reason=(
            f"mae_ratio={ratio_text} mae_delta_f={mae_delta:.3f} "
            f"bias_shift_f={bias_shift:.3f} "
            f"bias_worsening_f={bias_worsening:.3f} "
            f"mae={recent.mae:.3f}/{reference.mae:.3f}"
        ),
        recent=recent,
        reference=reference,
        mae_ratio=mae_ratio,
        mae_delta_f=mae_delta,
        bias_shift_f=bias_shift,
        bias_worsening_f=bias_worsening,
    )


ENSEMBLE_MODELS = frozenset({"gfs_seamless", "ecmwf_ifs025", "icon_seamless"})


class DriftMultiplierIndex:
    """Scope-local drift multipliers from a persisted report.

    Missing scopes fail closed (multiplier 0.0) when the index is supplied.
    For an ``ensemble`` prediction run, all configured member models must be
    present for the station/lead/statistic and the minimum multiplier is used,
    so a degraded or absent member cannot be hidden by healthy siblings.
    """

    def __init__(
        self,
        scopes: Iterable[dict[str, object]],
        *,
        ensemble_models: Iterable[str] = ENSEMBLE_MODELS,
    ) -> None:
        exact: dict[tuple[str, str, int, str], tuple[float, str]] = {}
        required_models = frozenset(ensemble_models)
        contexts: dict[
            tuple[str, int, str],
            dict[str, tuple[float, str]],
        ] = {}
        for scope in scopes:
            try:
                station_id = str(scope["station_id"])
                model = str(scope["model"])
                lead_days = int(scope["lead_days"])
                statistic = str(scope["statistic"])
                multiplier = float(scope["risk_multiplier"])
                status = str(scope.get("status", "unknown"))
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"invalid drift scope: {scope!r}") from exc
            if not 0.0 <= multiplier <= 1.0:
                raise ValueError(f"risk_multiplier out of range: {multiplier}")
            key = (station_id, model, lead_days, statistic)
            if key in exact:
                raise ValueError(f"duplicate drift scope: {key}")
            exact[key] = (multiplier, status)
            # Only ensemble members participate in the ensemble context.
            # A nowcast (or any other model) sharing the same station/lead/
            # statistic must not make ``set(candidates) != required_models``.
            if model in required_models:
                contexts.setdefault((station_id, lead_days, statistic), {})[model] = (
                    multiplier,
                    status,
                )
        self._exact = exact
        self._contexts = contexts
        self._models = required_models
        if not self._models:
            raise ValueError("ensemble_models cannot be empty")

    def multiplier(
        self,
        *,
        station_id: str,
        model: str,
        statistic: str,
        lead_days: int,
    ) -> tuple[float, str]:
        """Return ``(multiplier, reason)``; missing evidence returns 0.0."""
        # ``daily_refresh`` persists calibrated variants as ``<model>+calibration``.
        # Calibration changes probabilities, not the forecast residuals that
        # drift measures, so resolve the suffix to its base model.
        base_model = model.removesuffix("+calibration")
        if base_model == "ensemble":
            candidates = self._contexts.get((station_id, lead_days, statistic))
            if not candidates or set(candidates) != self._models:
                return 0.0, "drift_scope_missing"
            multiplier, status = min(candidates.values(), key=lambda item: item[0])
            return multiplier, f"drift_{status}"
        entry = self._exact.get((station_id, base_model, lead_days, statistic))
        if entry is None:
            return 0.0, "drift_scope_missing"
        multiplier, status = entry
        return multiplier, f"drift_{status}"
