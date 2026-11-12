"""Point-in-time prediction records.

The run captures the model/config and the last label used. Each bracket row
captures the probabilities and, when available, the market quote observed at
inference time. Nothing here is settlement truth; outcomes stay in labels.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from polyweather.domain.models import Bracket, SettlementStatistic


def book_quote_is_stale(
    *,
    observed_at: datetime,
    now: datetime,
    max_age_seconds: int,
) -> bool:
    """Return whether a book quote is older than the allowed age."""
    if max_age_seconds < 1:
        raise ValueError("max_age_seconds must be positive")
    return (now - observed_at).total_seconds() > max_age_seconds


@dataclass(frozen=True, slots=True)
class ModelVersion:
    model_version: str
    model_family: str
    data_cutoff: date
    config_hash: str
    config: dict[str, Any]
    artifact_path: str
    artifact_sha256: str


@dataclass(frozen=True, slots=True)
class PredictionRun:
    as_of: datetime
    data_cutoff: date
    target_date: date
    model: str
    model_version: str
    lead_days: int
    min_samples: int
    confidence: float
    config_hash: str
    config: dict[str, Any]


@dataclass(frozen=True, slots=True)
class BracketPrediction:
    station_id: str
    statistic: SettlementStatistic
    event_id: str | None
    event_slug: str | None
    market_id: str
    condition_id: str | None
    yes_token: str | None
    bracket: Bracket
    forecast_f: Decimal
    probability: float
    probability_lcb: float
    market_price: float | None
    market_price_source: str | None
    market_price_observed_at: datetime | None
    edge: float | None
    edge_lcb: float | None
    features_hash: str
    probability_ucb: float | None = None
