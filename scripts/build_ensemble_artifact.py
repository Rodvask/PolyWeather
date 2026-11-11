#!/usr/bin/env python
"""Build and register an equal-weight ensemble bundle from fitted artifacts."""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

from polyweather.domain.predictions import ModelVersion
from polyweather.models.artifacts import load_model_artifact
from polyweather.models.ensemble_artifacts import (
    ENSEMBLE_ARTIFACT_SCHEMA,
    ENSEMBLE_MODEL_FAMILY,
    ComponentArtifact,
    write_ensemble_artifact,
)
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
    parser.add_argument("--components", nargs="+", type=Path, required=True)
    parser.add_argument("--model-version", required=True)
    parser.add_argument("--artifact", type=Path, default=None)
    parser.add_argument(
        "--weights",
        default="equal",
        choices=("equal",),
        help="only equal weights are implemented",
    )
    args = parser.parse_args()

    model_version = args.model_version.strip()
    if not model_version or VERSION_RE.fullmatch(model_version) is None:
        parser.error("--model-version must match [A-Za-z0-9._-]+")
    path = args.artifact or Path("artifacts/models") / f"{model_version}.json"
    path = path.resolve()

    components: list[ComponentArtifact] = []
    for component_path in args.components:
        artifact = load_model_artifact(component_path)
        model = str(artifact.config.get("model") or "")
        if not model:
            print(f"{component_path}: artifact has no model config")
            return 1
        components.append(
            ComponentArtifact(
                model=model,
                path=component_path,
                artifact=artifact,
            ),
        )
    if len({component.model for component in components}) != len(components):
        print("components must have unique model names")
        return 1
    cutoffs = {component.artifact.data_cutoff for component in components}
    if len(cutoffs) != 1:
        print(f"components must share one data_cutoff, got {sorted(cutoffs)}")
        return 1
    leads = {int(component.artifact.config.get("lead_days", 0)) for component in components}
    if len(leads) != 1 or next(iter(leads)) < 1:
        print(f"components must share one positive lead_days, got {sorted(leads)}")
        return 1
    lead_days = next(iter(leads))
    data_cutoff = next(iter(cutoffs))

    with PostgresStore(args.dsn) as store:
        existing = store.model_version_sha256(model_version)
        if existing is not None:
            print(f"model_version={model_version} already registered sha256={existing}")
            return 1
        for component in components:
            registered = store.model_version_sha256(component.artifact.model_version)
            if registered is None:
                print(
                    f"component model_version={component.artifact.model_version!r} "
                    "is not registered",
                )
                return 1
            if registered != component.artifact.sha256:
                print(
                    f"component model_version={component.artifact.model_version!r} "
                    "registry sha256 mismatch",
                )
                return 1

        config = {
            "artifact_schema": ENSEMBLE_ARTIFACT_SCHEMA,
            "model_family": ENSEMBLE_MODEL_FAMILY,
            "model_version": model_version,
            "ensemble": "equal_weight",
            "lead_days": lead_days,
            "data_cutoff": data_cutoff.isoformat(),
            "min_samples": min(
                int(component.artifact.config.get("min_samples", 1)) for component in components
            ),
            "n_samples": sum(component.artifact.n_samples for component in components),
            "components": [
                {
                    "model": component.model,
                    "model_version": component.artifact.model_version,
                    "artifact_path": str(component.path.resolve()),
                    "artifact_sha256": component.artifact.sha256,
                    "data_cutoff": component.artifact.data_cutoff.isoformat(),
                    "lead_days": int(component.artifact.config.get("lead_days", 0)),
                }
                for component in sorted(components, key=lambda item: item.model)
            ],
        }
        artifact_sha256 = write_ensemble_artifact(
            path,
            model_version=model_version,
            components=tuple(components),
            config=config,
        )
        store.record_model_version(
            ModelVersion(
                model_version=model_version,
                model_family=ENSEMBLE_MODEL_FAMILY,
                data_cutoff=data_cutoff,
                config_hash=payload_hash(config),
                config=config,
                artifact_path=str(path),
                artifact_sha256=artifact_sha256,
            )
        )
        store.commit()

    print(
        f"model_version={model_version} components={len(components)} lead={lead_days} "
        f"cutoff={data_cutoff} artifact={path} sha256={artifact_sha256}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
