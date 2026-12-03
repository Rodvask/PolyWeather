"""Scoring helpers for settled bracket predictions."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from statistics import mean

from polyweather.models.baseline import expected_calibration_error
from polyweather.models.calibrate import calibration_slope


@dataclass(frozen=True, slots=True)
class ScoredBracket:
    group: str
    label: str
    probability: float
    outcome: bool
    market_price: float | None = None
    market_source: str | None = None
    market_observed_at: datetime | None = None
    station: str | None = None


@dataclass(frozen=True, slots=True)
class ReliabilityBin:
    """Observed frequency versus predicted probability for one bin."""

    lower: float
    upper: float
    count: int
    mean_probability: float
    observed_rate: float


def reliability_bins(
    rows: Iterable[ScoredBracket],
    *,
    bins: int = 10,
) -> list[ReliabilityBin]:
    """Return non-empty probability bins for a reliability diagram.

    Bins are left-closed and right-open, matching
    ``expected_calibration_error``. A well-calibrated model has
    ``observed_rate`` close to ``mean_probability`` in every populated bin.
    """
    if bins < 1:
        raise ValueError("bins must be positive")
    counts = [0] * bins
    probabilities = [0.0] * bins
    outcomes = [0] * bins
    for row in rows:
        probability = float(row.probability)
        if not 0.0 <= probability <= 1.0:
            raise ValueError(f"probability out of range: {probability}")
        index = min(int(probability * bins), bins - 1)
        counts[index] += 1
        probabilities[index] += probability
        outcomes[index] += int(bool(row.outcome))
    return [
        ReliabilityBin(
            lower=index / bins,
            upper=(index + 1) / bins,
            count=count,
            mean_probability=probabilities[index] / count,
            observed_rate=outcomes[index] / count,
        )
        for index, count in enumerate(counts)
        if count
    ]


def _binary_log_loss(probability: float, outcome: bool, *, epsilon: float = 1e-9) -> float:
    clipped = min(max(probability, epsilon), 1.0 - epsilon)
    return -math.log(clipped if outcome else 1.0 - clipped)


def summarize_predictions(rows: Iterable[ScoredBracket]) -> dict[str, float]:
    """Summarize bracket probabilities and optional fresh market quotes."""
    items = list(rows)
    if not items:
        return {
            "n": 0.0,
            "brier": float("nan"),
            "logloss": float("nan"),
            "ece": float("nan"),
            "calibration_slope": float("nan"),
            "top1": float("nan"),
            "n_market": 0.0,
            "model_brier_market": float("nan"),
            "market_brier": float("nan"),
            "market_logloss": float("nan"),
            "skill": float("nan"),
        }

    groups: dict[str, list[ScoredBracket]] = defaultdict(list)
    for item in items:
        groups[item.group].append(item)
    top1_hits = 0
    top1_groups = 0
    for group_rows in groups.values():
        actual = [row.label for row in group_rows if row.outcome]
        if len(actual) != 1:
            continue
        top1_groups += 1
        top = max(group_rows, key=lambda row: row.probability)
        top1_hits += int(top.label == actual[0])

    market_rows = [
        row
        for row in items
        if row.market_source == "book"
        and row.market_price is not None
        and row.market_observed_at is not None
    ]
    market_n = len(market_rows)
    if market_n:
        model_brier_market = mean(
            (row.probability - float(row.outcome)) ** 2 for row in market_rows
        )
        market_brier = mean(
            (float(row.market_price) - float(row.outcome)) ** 2 for row in market_rows
        )
        market_logloss = mean(
            _binary_log_loss(float(row.market_price), row.outcome) for row in market_rows
        )
        skill = 1.0 - model_brier_market / market_brier if market_brier > 0.0 else float("nan")
    else:
        model_brier_market = float("nan")
        market_brier = float("nan")
        market_logloss = float("nan")
        skill = float("nan")

    slope = calibration_slope((row.probability, row.outcome) for row in items)
    return {
        "n": float(len(items)),
        "brier": mean((row.probability - float(row.outcome)) ** 2 for row in items),
        "logloss": mean(_binary_log_loss(row.probability, row.outcome) for row in items),
        "ece": expected_calibration_error((row.probability, row.outcome) for row in items),
        "calibration_slope": float("nan") if slope is None else slope,
        "top1": top1_hits / top1_groups if top1_groups else float("nan"),
        "n_market": float(market_n),
        "model_brier_market": model_brier_market,
        "market_brier": market_brier,
        "market_logloss": market_logloss,
        "skill": skill,
    }


@dataclass(frozen=True, slots=True)
class StationScore:
    """Forward metrics for one station and the ladders behind them."""

    station: str
    n_ladders: int
    sufficient: bool
    metrics: dict[str, float]

    def as_record(self) -> dict[str, object]:
        """Return the JSON-safe record shared by the report CLIs."""
        return {
            "station": self.station,
            "n_ladders": self.n_ladders,
            "sufficient": self.sufficient,
            "metrics": {
                name: value if math.isfinite(value) else None
                for name, value in self.metrics.items()
            },
        }


MIN_STATION_LADDERS = 10


def summarize_stations(
    rows: Iterable[ScoredBracket],
    *,
    n_ladders: dict[str, int],
    min_ladders: int = MIN_STATION_LADDERS,
) -> list[StationScore]:
    """Break the forward metrics down by station.

    ``n_ladders`` holds the settled complete ladders per station: a challenger
    gate needs to see whether a version's gain is spread or driven by one
    station. A station below ``min_ladders`` keeps its Brier, log loss and
    market skill, but reports no calibration slope, because a handful of
    ladders cannot identify one. Rows without a station are not attributed.
    """
    if min_ladders < 1:
        raise ValueError("min_ladders must be positive")
    by_station: dict[str, list[ScoredBracket]] = defaultdict(list)
    for row in rows:
        if row.station is not None:
            by_station[row.station].append(row)
    scores: list[StationScore] = []
    for station in sorted(by_station):
        ladders = int(n_ladders.get(station, 0))
        sufficient = ladders >= min_ladders
        metrics = summarize_predictions(by_station[station])
        if not sufficient:
            metrics["calibration_slope"] = float("nan")
        scores.append(
            StationScore(
                station=station,
                n_ladders=ladders,
                sufficient=sufficient,
                metrics=metrics,
            ),
        )
    return scores


def select_latest_runs(
    rows: Iterable[tuple[int, datetime, str, date, int, str]],
) -> dict[tuple[str, date, int, str], int]:
    """Return the latest run id per version, target, lead, and station.

    Rows are ``(run_id, as_of, model_version, target_date, lead_days,
    station_id)``. The station is part of the key because the intraday nowcast
    persists one run per station, while the ensemble persists one run covering
    all stations. Ties on ``as_of`` break on the larger run id, matching
    deterministic SQL ordering. Scoring several snapshots of the same version
    would weight that version by how often the scheduler ran, not by
    independent events.
    """
    latest: dict[tuple[str, date, int, str], tuple[datetime, int]] = {}
    for run_id, as_of, model_version, target_date, lead_days, station_id in rows:
        key = (model_version, target_date, lead_days, station_id)
        candidate = (as_of, run_id)
        current = latest.get(key)
        if current is None or candidate > current:
            latest[key] = candidate
    return {key: run_id for key, (_, run_id) in latest.items()}
