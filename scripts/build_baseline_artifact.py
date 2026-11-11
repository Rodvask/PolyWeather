#!/usr/bin/env python
"""Fit the residual baseline and register a reproducible JSON artifact."""

from __future__ import annotations

import argparse
import os
import re
from datetime import date, timedelta
from pathlib import Path

from polyweather.domain.predictions import ModelVersion
from polyweather.models.artifacts import ARTIFACT_SCHEMA, MODEL_FAMILY, write_model_artifact
from polyweather.models.baseline import fit_residuals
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
    if args.min_samples < 1:
        parser.error("--min-samples must be positive")

    path = args.artifact or Path("artifacts/models") / f"{model_version}.json"
    path = path.resolve()

    with PostgresStore(args.dsn) as store:
        existing = store.model_version_sha256(model_version)
        if existing is not None:
            print(f"model_version={model_version} already registered sha256={existing}")
            return 1
        samples = list(
            store.training_samples(
                model=args.model,
                lead_days=args.lead,
                end=args.end,
            )
        )
        if not samples:
            print(f"no training samples for model={args.model} lead={args.lead}")
            return 1
        model = fit_residuals(samples, min_samples=args.min_samples)
        data_cutoff = max(sample.date_local for sample in samples)
        config = {
            "artifact_schema": ARTIFACT_SCHEMA,
            "model": args.model,
            "model_version": model_version,
            "model_family": MODEL_FAMILY,
            "lead_days": args.lead,
            "min_samples": args.min_samples,
            "data_cutoff": data_cutoff.isoformat(),
            "n_samples": len(samples),
            "forecast_table": "previous_daily_forecasts",
            "label_table": "settlement_labels",
        }
        artifact_sha256 = write_model_artifact(
            path,
            model=model,
            model_version=model_version,
            data_cutoff=data_cutoff,
            config=config,
        )
        store.record_model_version(
            ModelVersion(
                model_version=model_version,
                model_family=MODEL_FAMILY,
                data_cutoff=data_cutoff,
                config_hash=payload_hash(config),
                config=config,
                artifact_path=str(path),
                artifact_sha256=artifact_sha256,
            )
        )
        store.commit()

    print(
        f"model_version={model_version} train={len(samples)} groups={len(model.groups)} "
        f"cutoff={data_cutoff} artifact={path} sha256={artifact_sha256}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
