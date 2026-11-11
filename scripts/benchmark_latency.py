#!/usr/bin/env python
"""Measure pure in-process bracket inference latency for one artifact.

This isolates ``EmpiricalResidualModel.bracket_probabilities_with_lcb`` from
database, API, and process-startup costs. It is a lower bound, not end-to-end
latency; the G2 end-to-end check still needs the live prediction path.
"""

from __future__ import annotations

import argparse
import json
import time
from decimal import Decimal
from pathlib import Path

from polyweather.domain.models import SettlementStatistic
from polyweather.models.artifacts import NOWCAST_MODEL_FAMILY, load_model_artifact
from polyweather.models.evaluation import local_ladder

DEFAULT_ARTIFACT = Path("artifacts/models/nowcast-gfs-15h-2026-11-09.json")


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, default=DEFAULT_ARTIFACT)
    parser.add_argument("--station", default="polymarket_global:KLAX")
    parser.add_argument("--statistic", choices=("highest", "lowest"), default="highest")
    parser.add_argument("--month", type=int, default=11)
    parser.add_argument("--lead-days", type=int, default=15)
    parser.add_argument("--forecast", type=Decimal, default=Decimal("70"))
    parser.add_argument("--iterations", type=int, default=2000)
    parser.add_argument("--warmup", type=int, default=100)
    parser.add_argument("--max-p95-ms", type=float, default=500.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    if not 1 <= args.month <= 12:
        parser.error("--month must be in 1..12")
    if args.lead_days < 1:
        parser.error("--lead-days must be positive")
    if args.iterations < 1:
        parser.error("--iterations must be positive")
    if args.warmup < 0:
        parser.error("--warmup must be non-negative")
    if args.max_p95_ms <= 0:
        parser.error("--max-p95-ms must be positive")
    if not args.artifact.is_file():
        parser.error(f"artifact not found: {args.artifact}")

    artifact = load_model_artifact(
        args.artifact,
        allowed_families=(NOWCAST_MODEL_FAMILY,),
    )
    model_name = str(
        artifact.config.get("nowcast_model")
        or artifact.config.get("base_model")
        or artifact.config.get("model")
        or "nowcast@15",
    )
    brackets = local_ladder(args.forecast, radius=5, width=2)

    def infer() -> None:
        result = artifact.model.bracket_probabilities_with_lcb(
            station_id=args.station,
            statistic=SettlementStatistic(args.statistic),
            model=model_name,
            lead_days=args.lead_days,
            month=args.month,
            forecast_f=args.forecast,
            brackets=brackets,
        )
        if not result:
            raise RuntimeError("empty bracket probabilities")

    for _ in range(args.warmup):
        infer()

    samples_ms: list[float] = []
    for _ in range(args.iterations):
        started = time.perf_counter_ns()
        infer()
        samples_ms.append((time.perf_counter_ns() - started) / 1_000_000.0)

    summary = {
        "artifact": str(args.artifact),
        "model_version": artifact.model_version,
        "model": model_name,
        "station": args.station,
        "statistic": args.statistic,
        "brackets": len(brackets),
        "iterations": args.iterations,
        "warmup": args.warmup,
        "p50_ms": _percentile(samples_ms, 0.50),
        "p95_ms": _percentile(samples_ms, 0.95),
        "p99_ms": _percentile(samples_ms, 0.99),
        "max_ms": max(samples_ms),
        "threshold_ms": args.max_p95_ms,
        "pass": _percentile(samples_ms, 0.95) <= args.max_p95_ms,
        "scope": "pure_model_inference_only",
    }
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(
            f"artifact={summary['artifact']} version={summary['model_version']} "
            f"model={summary['model']} station={summary['station']} "
            f"brackets={summary['brackets']} iterations={summary['iterations']}",
        )
        print(
            f"p50_ms={summary['p50_ms']:.4f} p95_ms={summary['p95_ms']:.4f} "
            f"p99_ms={summary['p99_ms']:.4f} max_ms={summary['max_ms']:.4f} "
            f"threshold_ms={summary['threshold_ms']:.0f} pass={summary['pass']} "
            f"scope={summary['scope']}",
        )
    return 0 if bool(summary["pass"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
