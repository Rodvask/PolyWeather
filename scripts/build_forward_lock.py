#!/usr/bin/env python
"""Freeze the forward-test model set before any holdout outcomes are scored.

The manifest records the primary nowcast version, every registered model
version that has predictions on/after the forward start, its registered
artifact SHA, data cutoff, and the evaluation rule. Re-running is refused by
default so a lock cannot silently change after outcomes appear.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

from polyweather.models.artifacts import NOWCAST_MODEL_FAMILY, resolve_artifact_path
from polyweather.models.evaluation import FORWARD_TEST_START
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_OUTPUT = Path("docs/forward-lock.json")


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _date(value: str) -> date:
    return date.fromisoformat(value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=_date, default=FORWARD_TEST_START)
    parser.add_argument("--primary-version", default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--force", action="store_true", help="overwrite an existing manifest")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.start < FORWARD_TEST_START:
        parser.error(f"--start must be >= {FORWARD_TEST_START.isoformat()}")
    if args.output.exists() and not args.force and not args.dry_run:
        parser.error(f"{args.output} already exists; use --force to replace the lock")

    with PostgresStore(args.dsn) as store:
        rows = store.conn.execute(
            """
            SELECT DISTINCT r.model_version, m.model_family, m.data_cutoff,
                   m.artifact_path, m.artifact_sha256, m.config_hash, m.config,
                   m.created_at
            FROM prediction_runs r
            JOIN model_versions m ON m.model_version = r.model_version
            WHERE r.target_date >= %s
            ORDER BY m.data_cutoff, r.model_version
            """,
            (args.start,),
        ).fetchall()

    if not rows:
        print(f"no registered forward predictions on/after {args.start}")
        return 1

    models = []
    for (
        model_version,
        model_family,
        data_cutoff,
        artifact_path,
        artifact_sha256,
        config_hash,
        config,
        created_at,
    ) in rows:
        if data_cutoff >= args.start:
            print(
                f"refusing non-PIT model {model_version}: "
                f"data_cutoff={data_cutoff} >= start={args.start}",
            )
            return 1
        path = resolve_artifact_path(artifact_path)
        if not path.is_file():
            print(f"artifact missing for {model_version}: {path}")
            return 1
        actual_sha = _file_sha256(path)
        if actual_sha != artifact_sha256:
            print(
                f"artifact SHA mismatch for {model_version}: "
                f"registry={artifact_sha256} file={actual_sha}",
            )
            return 1
        models.append(
            {
                "model_version": model_version,
                "model_family": model_family,
                "data_cutoff": data_cutoff.isoformat(),
                "artifact_path": str(path.resolve()),
                "artifact_sha256": artifact_sha256,
                "config_hash": config_hash,
                "config": config,
                "registered_at": created_at.isoformat(),
            },
        )

    primary = args.primary_version
    if primary is None:
        candidates = [
            model
            for model in models
            if model["model_family"] == NOWCAST_MODEL_FAMILY
            and int(model["config"].get("cutoff_hour", -1)) == 15
        ]
        if not candidates:
            print("no registered nowcast@15 model in the forward set")
            return 1
        primary = max(candidates, key=lambda model: (model["data_cutoff"], model["registered_at"]))[
            "model_version"
        ]
    if primary not in {model["model_version"] for model in models}:
        print(f"primary version {primary} has no forward predictions")
        return 1
    for model in models:
        model["role"] = "primary" if model["model_version"] == primary else "secondary"

    core = {
        "schema_version": 1,
        "forward_start": args.start.isoformat(),
        "decision_cutoff_hour": 15,
        "cutoff_grace_minutes": 15,
        "primary_family": NOWCAST_MODEL_FAMILY,
        "primary_model_version": primary,
        "selection_rule": "latest_as_of_per_model_target_lead_station_before_cutoff",
        "models": models,
        "locked_at": datetime.now(UTC).isoformat(),
    }
    core["manifest_sha256"] = payload_hash(core)
    text = json.dumps(core, indent=2, sort_keys=True) + "\n"

    if args.dry_run:
        print(text)
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text)
    print(
        f"wrote {args.output} primary={primary} models={len(models)} "
        f"sha256={core['manifest_sha256']}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
