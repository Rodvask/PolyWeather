#!/usr/bin/env python
"""Fit and register a point-in-time METAR nowcast residual artifact."""

from __future__ import annotations

import argparse
import os
import re
from datetime import date, timedelta
from pathlib import Path

from polyweather.domain.models import SettlementStatistic
from polyweather.domain.predictions import ModelVersion
from polyweather.domain.stations import initial_stations
from polyweather.features.nowcast import observed_so_far_f
from polyweather.models.artifacts import (
    ARTIFACT_SCHEMA,
    NOWCAST_MODEL_FAMILY,
    write_model_artifact,
)
from polyweather.models.baseline import ForecastSample, fit_residuals
from polyweather.models.nowcast import nowcast_anchor
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
VERSION_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--model", default="gfs_seamless")
    parser.add_argument("--lead", type=int, default=1)
    parser.add_argument("--cutoff-hour", type=int, default=15)
    parser.add_argument("--late-high-hour", type=int, default=15)
    parser.add_argument("--min-samples", type=int, default=60)
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=1),
    )
    parser.add_argument("--model-version", required=True)
    parser.add_argument("--artifact", type=Path, default=None)
    args = parser.parse_args()

    model_version = args.model_version.strip()
    if not model_version or VERSION_RE.fullmatch(model_version) is None:
        parser.error("--model-version must match [A-Za-z0-9._-]+")
    if args.lead < 1 or args.lead > 7:
        parser.error("--lead must be in 1..7")
    if not 0 <= args.cutoff_hour <= 23:
        parser.error("--cutoff-hour must be in 0..23")
    if not 0 <= args.late_high_hour <= 23:
        parser.error("--late-high-hour must be in 0..23")
    if args.min_samples < 1:
        parser.error("--min-samples must be positive")

    path = args.artifact or Path("artifacts/models") / f"{model_version}.json"
    path = path.resolve()
    nowcast_model = f"nowcast@{args.cutoff_hour}"
    stations = {station.station_id: station for station in initial_stations()}

    with PostgresStore(args.dsn) as store:
        existing = store.model_version_sha256(model_version)
        if existing is not None:
            print(f"model_version={model_version} already registered sha256={existing}")
            return 1
        base_samples = list(
            store.training_samples(
                model=args.model,
                lead_days=args.lead,
                end=args.end,
            ),
        )
        if not base_samples:
            print(f"no training samples for model={args.model} lead={args.lead}")
            return 1

        nowcast_samples: list[ForecastSample] = []
        missing = 0
        for sample in base_samples:
            station = stations.get(sample.station_id)
            if station is None:
                missing += 1
                continue
            observed = observed_so_far_f(
                store,
                station,
                sample.date_local,
                sample.statistic,
                args.cutoff_hour,
                sources=("iem_asos",),
            )
            if observed is None:
                missing += 1
                continue
            anchor = nowcast_anchor(
                sample.statistic,
                observed_f=observed,
                forecast_f=sample.forecast_f,
                cutoff_hour=args.cutoff_hour,
                late_high_hour=args.late_high_hour,
            )
            nowcast_samples.append(
                ForecastSample(
                    station_id=sample.station_id,
                    date_local=sample.date_local,
                    statistic=sample.statistic,
                    model=nowcast_model,
                    lead_days=args.cutoff_hour,
                    forecast_f=anchor,
                    observed_f=sample.observed_f,
                ),
            )
        if not nowcast_samples:
            print("no nowcast samples with observations before the cutoff")
            return 1

        model = fit_residuals(nowcast_samples, min_samples=args.min_samples)
        data_cutoff = max(sample.date_local for sample in nowcast_samples)
        config = {
            "artifact_schema": ARTIFACT_SCHEMA,
            "model": args.model,
            "base_model": args.model,
            "model_version": model_version,
            "model_family": NOWCAST_MODEL_FAMILY,
            "mode": "nowcast",
            "nowcast_model": nowcast_model,
            "cutoff_hour": args.cutoff_hour,
            "late_high_hour": args.late_high_hour,
            "lead_days": args.lead,
            "min_samples": args.min_samples,
            "data_cutoff": data_cutoff.isoformat(),
            "n_samples": len(nowcast_samples),
            "missing_samples": missing,
            "forecast_table": "previous_daily_forecasts",
            "label_table": "settlement_labels",
            "observation_source": "iem_asos",
        }
        artifact_sha256 = write_model_artifact(
            path,
            model=model,
            model_version=model_version,
            data_cutoff=data_cutoff,
            config=config,
            model_family=NOWCAST_MODEL_FAMILY,
        )
        store.record_model_version(
            ModelVersion(
                model_version=model_version,
                model_family=NOWCAST_MODEL_FAMILY,
                data_cutoff=data_cutoff,
                config_hash=payload_hash(config),
                config=config,
                artifact_path=str(path),
                artifact_sha256=artifact_sha256,
            ),
        )
        store.commit()

    statistics = {statistic.value for statistic in SettlementStatistic}
    for statistic in statistics:
        count = sum(sample.statistic.value == statistic for sample in nowcast_samples)
        print(f"statistic={statistic} n={count}")
    print(
        f"model_version={model_version} model={nowcast_model} train={len(nowcast_samples)} "
        f"missing={missing} groups={len(model.groups)} cutoff={data_cutoff} "
        f"artifact={path} sha256={artifact_sha256}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
