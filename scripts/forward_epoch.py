#!/usr/bin/env python
"""Register a new pre-outcome forward epoch from registered artifacts.

An epoch is created before any settled label exists for targets on or after its
``forward_start``. The script verifies every selected artifact against the model
registry and writes a manifest in the same schema the evaluator and the
intraday nowcast already consume. It does not create predictions and it never
rewrites an existing epoch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

from polyweather.models.evaluation import FORWARD_TEST_START
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SELECTION_RULE = "latest_as_of_per_model_target_lead_station_before_cutoff"


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(
    models: list[dict[str, object]],
    *,
    forward_start: date,
    primary: str,
    locked_at: datetime,
    cutoff_hour: int = 15,
    grace_minutes: int = 15,
) -> dict[str, object]:
    """Build and hash a manifest; reject non-point-in-time model rows."""
    if not models:
        raise ValueError("at least one model is required")
    rows = {str(row["model_version"]): row for row in models}
    if primary not in rows:
        raise ValueError(f"primary model {primary!r} is not in the model list")
    normalized: list[dict[str, object]] = []
    for row in models:
        cutoff = date.fromisoformat(str(row["data_cutoff"]))
        if cutoff >= forward_start:
            raise ValueError(
                f"{row['model_version']} data_cutoff {cutoff} is not before "
                f"epoch start {forward_start}",
            )
        version = str(row["model_version"])
        normalized.append(
            {**row, "role": "primary" if version == primary else "secondary"},
        )
    payload: dict[str, object] = {
        "schema_version": 1,
        "forward_start": forward_start.isoformat(),
        "primary_family": str(rows[primary]["model_family"]),
        "primary_model_version": primary,
        "decision_cutoff_hour": cutoff_hour,
        "cutoff_grace_minutes": grace_minutes,
        "selection_rule": SELECTION_RULE,
        "locked_at": locked_at.isoformat(),
        "models": sorted(
            normalized,
            key=lambda row: (str(row["model_version"]) != primary, str(row["model_version"])),
        ),
    }
    payload["manifest_sha256"] = payload_hash(payload)
    return payload


def _load_models(
    dsn: str,
    primary: str,
    secondaries: list[str],
) -> list[dict[str, object]]:
    versions = [primary, *secondaries]
    if len(set(versions)) != len(versions):
        raise ValueError("model versions must be unique")
    with PostgresStore(dsn) as store:
        rows = store.conn.execute(
            """
            SELECT model_version, model_family, created_at, data_cutoff,
                   config_hash, config, artifact_path, artifact_sha256
            FROM model_versions
            WHERE model_version = ANY(%s)
            """,
            (versions,),
        ).fetchall()
    found = {str(row[0]): row for row in rows}
    missing = [version for version in versions if version not in found]
    if missing:
        raise ValueError(f"unregistered model versions: {', '.join(missing)}")
    models: list[dict[str, object]] = []
    for version in versions:
        row = found[version]
        artifact_path = Path(str(row[6]))
        if not artifact_path.is_file():
            raise ValueError(f"artifact not found for {version}: {artifact_path}")
        actual_sha = _sha256_file(artifact_path)
        if actual_sha != str(row[7]):
            raise ValueError(f"artifact SHA mismatch for {version}")
        models.append(
            {
                "model_version": version,
                "model_family": str(row[1]),
                "registered_at": row[2].isoformat(),
                "data_cutoff": row[3].isoformat(),
                "config_hash": str(row[4]),
                "config": row[5],
                "artifact_path": str(artifact_path),
                "artifact_sha256": actual_sha,
                "role": "primary" if version == primary else "secondary",
            },
        )
    return models


def _assert_no_outcomes(dsn: str, forward_start: date) -> None:
    with PostgresStore(dsn) as store:
        row = store.conn.execute(
            "SELECT count(*) FROM settlement_labels WHERE date_local >= %s",
            (forward_start,),
        ).fetchone()
    if row is not None and int(row[0]) > 0:
        raise ValueError(
            f"settlement labels exist on or after {forward_start.isoformat()}; "
            "a new epoch must be registered before outcomes",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=_date, required=True)
    parser.add_argument("--primary-version", required=True)
    parser.add_argument(
        "--secondary-version",
        action="append",
        default=[],
        help="repeat for each diagnostic model; primary is always included",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="manifest path (default: docs/forward-lock-<start>.json)",
    )
    parser.add_argument("--cutoff-hour", type=int, default=15)
    parser.add_argument("--grace-minutes", type=int, default=15)
    parser.add_argument("--force", action="store_true", help="overwrite the output file")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.start < FORWARD_TEST_START:
        parser.error(f"--start must be >= {FORWARD_TEST_START.isoformat()}")
    if args.out is None:
        args.out = ROOT / "docs" / f"forward-lock-{args.start.isoformat()}.json"
    if args.out.exists() and not args.force:
        parser.error(f"{args.out} already exists; use --force to replace it")
    try:
        _assert_no_outcomes(args.dsn, args.start)
        models = _load_models(args.dsn, args.primary_version, args.secondary_version)
        manifest = build_manifest(
            models,
            forward_start=args.start,
            primary=args.primary_version,
            locked_at=datetime.now(UTC),
            cutoff_hour=args.cutoff_hour,
            grace_minutes=args.grace_minutes,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    if args.dry_run:
        print(text, end="")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out} sha256={manifest['manifest_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
