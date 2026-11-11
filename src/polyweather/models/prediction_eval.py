"""Scoring helpers for settled bracket predictions."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from statistics import mean

from polyweather.models.baseline import expected_calibration_error


@dataclass(frozen=True, slots=True)
class ScoredBracket:
    group: str
    label: str
    probability: float
    outcome: bool
    market_price: float | None = None
    market_source: str | None = None
    market_observed_at: datetime | None = None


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

    return {
        "n": float(len(items)),
        "brier": mean((row.probability - float(row.outcome)) ** 2 for row in items),
        "logloss": mean(_binary_log_loss(row.probability, row.outcome) for row in items),
        "ece": expected_calibration_error((row.probability, row.outcome) for row in items),
        "top1": top1_hits / top1_groups if top1_groups else float("nan"),
        "n_market": float(market_n),
        "model_brier_market": model_brier_market,
        "market_brier": market_brier,
        "market_logloss": market_logloss,
        "skill": skill,
    }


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
