"""Shared loading and validation of persisted drift multipliers.

The same report drives preflight sizing and the automated paper-shadow path.
Keeping the PIT/freshness checks here prevents the two callers from drifting
apart.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from polyweather.models.drift import DriftMultiplierIndex

if TYPE_CHECKING:
    from polyweather.storage.postgres import PostgresStore


@dataclass(frozen=True, slots=True)
class DriftReport:
    index: DriftMultiplierIndex
    report_hash: str
    start: date
    end: date


def load_drift_report(path: Path) -> DriftReport:
    """Load a complete, unfiltered drift report from a JSON file."""
    raw = path.read_bytes()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("drift report must be a JSON object")
    if payload.get("complete") is not True:
        raise ValueError(
            "drift report is filtered/incomplete; regenerate without "
            "--only-degraded, --station, --model or --lead",
        )
    scopes = payload.get("scopes")
    if not isinstance(scopes, list):
        raise ValueError("drift report must contain a scopes list")
    try:
        start = date.fromisoformat(str(payload["start"]))
        end = date.fromisoformat(str(payload["end"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("drift report needs valid start/end dates") from exc
    if start > end:
        raise ValueError("drift report start is after end")
    return DriftReport(
        index=DriftMultiplierIndex(scopes),
        report_hash=hashlib.sha256(raw).hexdigest(),
        start=start,
        end=end,
    )


def load_latest_drift_report(
    store: PostgresStore,
    *,
    as_of: date,
    max_age_days: int,
) -> DriftReport | None:
    """Load the latest complete, PIT-safe snapshot within the freshness bound."""
    latest = store.latest_complete_drift_report(
        as_of=as_of,
        max_age_days=max_age_days,
    )
    if latest is None:
        return None
    payload, report_hash = latest
    try:
        start = date.fromisoformat(str(payload["start"]))
        end = date.fromisoformat(str(payload["end"]))
        index = DriftMultiplierIndex(payload["scopes"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"latest drift report is invalid: {exc}") from exc
    report = DriftReport(
        index=index,
        report_hash=report_hash,
        start=start,
        end=end,
    )
    validate_drift_age(
        report_end=report.end,
        as_of=as_of,
        max_age_days=max_age_days,
    )
    return report


def validate_drift_age(
    *,
    report_end: date,
    as_of: date,
    max_age_days: int,
) -> None:
    """Reject a report that is not strictly before ``as_of`` or is stale."""
    if max_age_days < 0:
        raise ValueError("max_age_days must be non-negative")
    if report_end >= as_of:
        raise ValueError(
            f"drift report end {report_end} is not before run as_of {as_of}",
        )
    age_days = (as_of - report_end).days
    if age_days > max_age_days:
        raise ValueError(
            f"drift report is stale: end={report_end} age={age_days}d max={max_age_days}d",
        )
