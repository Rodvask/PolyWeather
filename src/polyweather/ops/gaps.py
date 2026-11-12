"""Small, pure helpers for timestamp-gap reports."""

from __future__ import annotations

from datetime import datetime, timedelta


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


def gaps(timestamps: list[datetime], *, warmup_minutes: float = 0.0) -> list[float]:
    """Return gaps between unique timestamps, excluding the warmup period."""
    ordered = sorted(set(timestamps))
    if not ordered:
        return []
    warmup_end = ordered[0] + timedelta(minutes=warmup_minutes)
    return [
        (right - left).total_seconds()
        for left, right in zip(ordered, ordered[1:], strict=False)
        if left >= warmup_end
    ]


def summary(gaps: list[float]) -> dict[str, float | int]:
    return {
        "n_gaps": len(gaps),
        "p50_s": percentile(gaps, 0.50),
        "p95_s": percentile(gaps, 0.95),
        "p99_s": percentile(gaps, 0.99),
        "max_s": max(gaps, default=0.0),
        "gt_5s": sum(gap > 5.0 for gap in gaps),
        "gt_120s": sum(gap > 120.0 for gap in gaps),
    }
