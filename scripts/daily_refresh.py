#!/usr/bin/env python
"""Build daily residual/ensemble artifacts and persist active-bracket predictions.

The pipeline is intentionally a thin orchestrator over the already-tested
builders and inference CLI:

1. take the latest settled label date as the common data cutoff;
2. build (or reuse) GFS/ECMWF/ICON baseline artifacts for each lead;
3. build (or reuse) the equal-weight ensemble bundle for each lead;
4. build (or reuse) the point-in-time METAR nowcast residual artifact;
5. persist one prediction run per target/model version/lead using the
   registered ensemble champion when present, otherwise the fresh bundle.

``--build-only`` stops after step 4 so a caller can refresh market books
immediately before the final fast prediction pass.

A nowcast rebuild failure is a warning by default so an observation gap cannot
abort the ensemble pipeline; ``--require-nowcast`` makes it fatal. The last
registered artifact remains in service and the admin freshness check surfaces
it if it goes stale.

Re-running after a partial failure is safe: registered artifacts are verified
and reused, and an existing prediction run is not duplicated. Calibration
candidate runs are the exception: a partial candidate run that does not cover
the latest uncalibrated run's station/statistic keys is completed by a fresh
run. ``--force`` persists a fresh run at the current decision time; the daily
shadow cycle uses ``--build-only`` first, then collects books for each target,
then runs ``--force`` so predictions use books observed before the decision.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

from polyweather.models.artifacts import (
    NOWCAST_MODEL_FAMILY,
    load_model_artifact,
    resolve_artifact_path,
)
from polyweather.models.calibration_artifacts import (
    CALIBRATION_MODEL_FAMILY,
    CalibrationArtifact,
    load_calibration_artifact,
)
from polyweather.models.ensemble_artifacts import (
    ENSEMBLE_MODEL_FAMILY,
    ComponentArtifact,
    load_ensemble_artifact,
)
from polyweather.models.evaluation import FORWARD_TEST_START
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_DIR = ROOT / "artifacts" / "models"
DEFAULT_FORWARD_LOCK = ROOT / "docs" / "forward-lock-2026-12-06.json"
MODELS = ("gfs_seamless", "ecmwf_ifs025", "icon_seamless")
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_MIN_SAMPLES = 60


def _min_samples_suffix(min_samples: int) -> str:
    if min_samples == DEFAULT_MIN_SAMPLES:
        return ""
    return f"-min{min_samples}"


def _latest_prediction_keys(
    store: PostgresStore,
    *,
    target_date: date,
    lead_days: int,
    model: str,
    model_version: str | None = None,
) -> set[tuple[str, str]] | None:
    """Return station/statistic keys from the latest matching run, if any."""
    query = """
        SELECT run_id
        FROM prediction_runs
        WHERE target_date = %s AND model = %s AND lead_days = %s
    """
    params: list[object] = [target_date, model, lead_days]
    if model_version is not None:
        query += " AND model_version = %s"
        params.append(model_version)
    query += " ORDER BY as_of DESC, run_id DESC LIMIT 1"
    row = store.conn.execute(query, params).fetchone()
    if row is None:
        return None
    keys = store.conn.execute(
        """
        SELECT DISTINCT station_id, statistic
        FROM bracket_predictions
        WHERE run_id = %s
        """,
        (int(row[0]),),
    ).fetchall()
    return {(str(station), str(statistic)) for station, statistic in keys}


def _prediction_coverage_complete(
    store: PostgresStore,
    *,
    target_date: date,
    lead_days: int,
    model: str,
    model_version: str,
) -> bool:
    """Return whether a run covers the latest uncalibrated station/stat keys.

    A persisted run can be partial (for example, a manual one-station
    calibration run). Existence alone must not suppress a later daily pass.
    """
    reference = _latest_prediction_keys(
        store,
        target_date=target_date,
        lead_days=lead_days,
        model="ensemble",
    )
    if reference is None:
        return store.prediction_run_exists(
            target_date=target_date,
            model=model,
            model_version=model_version,
            lead_days=lead_days,
        )
    actual = _latest_prediction_keys(
        store,
        target_date=target_date,
        lead_days=lead_days,
        model=model,
        model_version=model_version,
    )
    return actual is not None and reference <= actual


def _baseline_version(
    model: str,
    cutoff: date,
    lead: int,
    *,
    min_samples: int = DEFAULT_MIN_SAMPLES,
) -> str:
    suffix = _min_samples_suffix(min_samples)
    return f"residual-{model}-{cutoff.isoformat()}-lead{lead}{suffix}"


def _ensemble_version(
    cutoff: date,
    lead: int,
    *,
    min_samples: int = DEFAULT_MIN_SAMPLES,
) -> str:
    suffix = _min_samples_suffix(min_samples)
    return f"ensemble-equal-weight-refresh-{cutoff.isoformat()}-lead{lead}{suffix}"


def _nowcast_version(
    cutoff: date,
    base_model: str,
    lead: int,
    cutoff_hour: int,
) -> str:
    return f"nowcast-{cutoff_hour:02d}-{cutoff.isoformat()}-{base_model}-lead{lead}"


def _command(*parts: object) -> list[str]:
    return [str(part) for part in parts]


def _champion_version(
    store: PostgresStore,
    *,
    family: str,
    lead_days: int,
) -> str | None:
    rows = store.conn.execute(
        """
        SELECT model_version
        FROM model_versions
        WHERE status = 'champion'
          AND model_family = %s
          AND NULLIF(config->>'lead_days', '')::int = %s
        ORDER BY model_version
        """,
        (family, lead_days),
    ).fetchall()
    if len(rows) > 1:
        versions = ", ".join(str(row[0]) for row in rows)
        raise RuntimeError(f"multiple champions for {family} lead={lead_days}: {versions}")
    return None if not rows else str(rows[0][0])


def _run(command: list[str], *, dry_run: bool, env: dict[str, str]) -> None:
    print("$ " + " ".join(shlex.quote(part) for part in command))
    if dry_run:
        return
    result = subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )
    if result.stdout.strip():
        print(result.stdout.rstrip())
    if result.stderr.strip():
        print(result.stderr.rstrip(), file=sys.stderr)
    if result.returncode != 0:
        raise RuntimeError(f"command failed with exit code {result.returncode}")


def _verified_component(
    *,
    store: PostgresStore,
    model: str,
    version: str,
    path: Path,
    cutoff: date,
    lead: int,
    min_samples: int,
) -> ComponentArtifact:
    artifact = load_model_artifact(path)
    registered = store.model_version_sha256(version)
    if registered is None:
        raise RuntimeError(f"model_version={version} is not registered")
    if artifact.model_version != version:
        raise RuntimeError(f"artifact version mismatch for {version}")
    if artifact.sha256 != registered:
        raise RuntimeError(f"artifact sha256 mismatch for {version}")
    if artifact.data_cutoff != cutoff:
        raise RuntimeError(
            f"artifact {version} cutoff={artifact.data_cutoff} != requested {cutoff}",
        )
    if int(artifact.config.get("lead_days", 0)) != lead:
        raise RuntimeError(f"artifact {version} lead mismatch")
    if artifact.config.get("model") != model:
        raise RuntimeError(f"artifact {version} model mismatch")
    if int(artifact.config.get("min_samples", 0)) != min_samples:
        raise RuntimeError(f"artifact {version} min_samples mismatch")
    return ComponentArtifact(model=model, path=path, artifact=artifact)


def _verified_bundle(
    *,
    store: PostgresStore,
    version: str,
    path: Path,
    cutoff: date,
    lead: int,
    min_samples: int,
) -> None:
    bundle = load_ensemble_artifact(path)
    registered = store.model_version_sha256(version)
    if registered is None:
        raise RuntimeError(f"model_version={version} is not registered")
    if bundle.model_version != version:
        raise RuntimeError(f"bundle version mismatch for {version}")
    if bundle.sha256 != registered:
        raise RuntimeError(f"bundle sha256 mismatch for {version}")
    if bundle.data_cutoff != cutoff:
        raise RuntimeError(
            f"bundle {version} cutoff={bundle.data_cutoff} != requested {cutoff}",
        )
    if bundle.lead_days != lead:
        raise RuntimeError(f"bundle {version} lead mismatch")
    if bundle.config.get("model_family") != ENSEMBLE_MODEL_FAMILY:
        raise RuntimeError(f"bundle {version} family mismatch")
    if len(bundle.components) != len(MODELS):
        raise RuntimeError(f"bundle {version} does not have {len(MODELS)} components")
    if int(bundle.config.get("min_samples", 0)) != min_samples:
        raise RuntimeError(f"bundle {version} min_samples mismatch")


def _verified_nowcast(
    *,
    store: PostgresStore,
    version: str,
    path: Path,
    cutoff: date,
    base_model: str,
    lead: int,
    cutoff_hour: int,
    late_high_hour: int,
    min_samples: int,
) -> None:
    artifact = load_model_artifact(
        path,
        allowed_families=(NOWCAST_MODEL_FAMILY,),
    )
    registered = store.model_version_sha256(version)
    if registered is None:
        raise RuntimeError(f"model_version={version} is not registered")
    if artifact.model_version != version:
        raise RuntimeError(f"nowcast version mismatch for {version}")
    if artifact.sha256 != registered:
        raise RuntimeError(f"nowcast sha256 mismatch for {version}")
    if artifact.data_cutoff > cutoff:
        raise RuntimeError(
            f"nowcast {version} cutoff={artifact.data_cutoff} > requested {cutoff}",
        )
    if artifact.config.get("model_family") != NOWCAST_MODEL_FAMILY:
        raise RuntimeError(f"nowcast {version} family mismatch")
    if artifact.config.get("model") != base_model:
        raise RuntimeError(f"nowcast {version} base model mismatch")
    if int(artifact.config.get("lead_days", 0)) != lead:
        raise RuntimeError(f"nowcast {version} lead mismatch")
    if int(artifact.config.get("cutoff_hour", -1)) != cutoff_hour:
        raise RuntimeError(f"nowcast {version} cutoff_hour mismatch")
    if int(artifact.config.get("late_high_hour", -1)) != late_high_hour:
        raise RuntimeError(f"nowcast {version} late_high_hour mismatch")
    if int(artifact.config.get("min_samples", 0)) != min_samples:
        raise RuntimeError(f"nowcast {version} min_samples mismatch")


def _load_calibration(
    path: Path,
    *,
    expected_lead: int | None = None,
    expected_version: str | None = None,
) -> tuple[int, CalibrationArtifact, Path]:
    """Load and validate an ensemble calibration artifact."""
    path = resolve_artifact_path(path)
    artifact = load_calibration_artifact(path)
    lead = int(artifact.config["lead_days"])
    if expected_lead is not None and lead != expected_lead:
        raise ValueError(f"lead={lead} != expected {expected_lead}")
    if expected_version is not None and artifact.model_version != expected_version:
        raise ValueError(
            f"artifact version={artifact.model_version} != registry {expected_version}",
        )
    if artifact.config.get("base_model_family") != ENSEMBLE_MODEL_FAMILY:
        raise ValueError(f"not for the ensemble family: {path}")
    fitted_models = artifact.config.get("base_models")
    if not isinstance(fitted_models, list) or sorted(
        str(model) for model in fitted_models
    ) != sorted(MODELS):
        raise ValueError(f"base_models do not match {list(MODELS)}: {path}")
    return lead, artifact, path


def _forward_start(path: Path) -> date:
    """Load and verify the active epoch's pre-registration boundary."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("forward lock must be a JSON object")
    declared = payload.pop("manifest_sha256", None)
    if not declared or declared != payload_hash(payload):
        raise ValueError("forward manifest SHA-256 does not match its contents")
    raw = payload.get("forward_start")
    if not raw:
        raise ValueError("forward lock has no forward_start")
    return date.fromisoformat(str(raw))


def _latest_calibration_version(
    store: PostgresStore,
    *,
    lead: int,
    target_date: date,
    forward_start: date,
) -> tuple[str, str] | None:
    """Return the newest calibration row that is PIT before ``target_date``."""
    row = store.conn.execute(
        """
        SELECT model_version, artifact_path
        FROM model_versions
        WHERE model_family = %s
          AND config->>'base_model_family' = %s
          AND (config->>'lead_days')::int = %s
          AND data_cutoff < %s
          AND data_cutoff < %s
        ORDER BY data_cutoff DESC, created_at DESC, model_version DESC
        LIMIT 1
        """,
        (
            CALIBRATION_MODEL_FAMILY,
            ENSEMBLE_MODEL_FAMILY,
            lead,
            forward_start,
            target_date,
        ),
    ).fetchone()
    if row is None:
        return None
    return str(row[0]), str(row[1])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--horizon", type=int, default=2)
    parser.add_argument(
        "--min-samples",
        type=int,
        default=DEFAULT_MIN_SAMPLES,
        help="minimum training samples; non-default values add -minN to artifact versions",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="persist a new prediction run even if one exists for the target/version",
    )
    parser.add_argument(
        "--build-only",
        action="store_true",
        help="build and verify artifacts but do not persist predictions",
    )
    parser.add_argument(
        "--ignore-champion",
        action="store_true",
        help="use the freshly built ensemble bundle instead of the registered champion",
    )
    parser.add_argument(
        "--skip-nowcast",
        action="store_true",
        help="do not build/verify the daily point-in-time nowcast artifact",
    )
    parser.add_argument(
        "--require-nowcast",
        action="store_true",
        help="fail the refresh when the nowcast artifact cannot be built or verified",
    )
    parser.add_argument(
        "--nowcast-base-model",
        default="gfs_seamless",
        help="base forecast model for the nowcast residual artifact",
    )
    parser.add_argument(
        "--nowcast-lead",
        type=int,
        default=1,
        help="base forecast lead for the nowcast residual artifact (1..7)",
    )
    parser.add_argument(
        "--nowcast-cutoff-hour",
        type=int,
        default=15,
        help="station-local observation cutoff hour for the nowcast artifact",
    )
    parser.add_argument(
        "--nowcast-late-high-hour",
        type=int,
        default=15,
        help="hour after which the nowcast treats the day's high as settled",
    )
    calibration_source = parser.add_mutually_exclusive_group()
    calibration_source.add_argument(
        "--calibration-artifact",
        type=Path,
        action="append",
        default=[],
        help="registered calibration layer for its lead; repeat per lead",
    )
    calibration_source.add_argument(
        "--calibration-latest",
        action="store_true",
        help=(
            "use the latest registered calibration artifact for each lead "
            "with cutoff before the active forward epoch"
        ),
    )
    parser.add_argument(
        "--forward-lock",
        type=Path,
        default=DEFAULT_FORWARD_LOCK,
        help="active epoch manifest for the pre-epoch cutoff",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.horizon < 1 or args.horizon > 7:
        parser.error("--horizon must be in 1..7")
    if args.min_samples < 1:
        parser.error("--min-samples must be positive")
    if args.nowcast_lead < 1 or args.nowcast_lead > 7:
        parser.error("--nowcast-lead must be in 1..7")
    if not 0 <= args.nowcast_cutoff_hour <= 23:
        parser.error("--nowcast-cutoff-hour must be in 0..23")
    if not 0 <= args.nowcast_late_high_hour <= 23:
        parser.error("--nowcast-late-high-hour must be in 0..23")
    if args.skip_nowcast and args.require_nowcast:
        parser.error("--skip-nowcast and --require-nowcast are mutually exclusive")

    calibration_by_lead: dict[int, tuple[CalibrationArtifact, Path]] = {}
    for path in args.calibration_artifact:
        try:
            calibration_lead, artifact, valid_path = _load_calibration(path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"invalid calibration artifact {path}: {exc}")
            return 1
        if calibration_lead in calibration_by_lead:
            print(f"duplicate calibration artifact for lead={calibration_lead}")
            return 1
        calibration_by_lead[calibration_lead] = (artifact, valid_path)

    child_env = {**os.environ, "DATABASE_URL": args.dsn}

    forward_start = FORWARD_TEST_START
    if args.calibration_latest:
        try:
            forward_start = _forward_start(args.forward_lock)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"invalid forward lock {args.forward_lock}: {exc}")
            return 2

    with PostgresStore(args.dsn) as store:
        latest = store.latest_label_date()
        if latest is None:
            print("no settled labels; cannot build artifacts")
            return 1
        cutoff = min(latest, args.date - timedelta(days=1))
        if cutoff >= args.date:
            print(f"no usable cutoff before {args.date}")
            return 1
        print(f"date={args.date} horizon={args.horizon} cutoff={cutoff}")

        if args.calibration_latest:
            for lead in range(1, args.horizon + 1):
                row = _latest_calibration_version(
                    store,
                    lead=lead,
                    target_date=args.date,
                    forward_start=forward_start,
                )
                if row is None:
                    print(
                        f"warning: no pre-epoch calibration artifact for "
                        f"lead={lead}; leaving it uncalibrated",
                    )
                    continue
                version, artifact_path = row
                path = resolve_artifact_path(artifact_path)
                try:
                    (
                        calibration_lead,
                        artifact,
                        valid_path,
                    ) = _load_calibration(
                        path,
                        expected_lead=lead,
                        expected_version=str(version),
                    )
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    print(f"invalid calibration artifact {path}: {exc}")
                    return 1
                calibration_by_lead[calibration_lead] = (artifact, valid_path)
                print(
                    f"calibration lead={lead} version={artifact.model_version} "
                    f"cutoff={artifact.data_cutoff}",
                )

        if not args.skip_nowcast:
            nowcast_version = _nowcast_version(
                cutoff,
                args.nowcast_base_model,
                args.nowcast_lead,
                args.nowcast_cutoff_hour,
            )
            nowcast_path = ARTIFACT_DIR / f"{nowcast_version}.json"
            try:
                if store.model_version_sha256(nowcast_version) is None:
                    _run(
                        _command(
                            sys.executable,
                            ROOT / "scripts" / "build_nowcast_artifact.py",
                            "--model",
                            args.nowcast_base_model,
                            "--lead",
                            args.nowcast_lead,
                            "--cutoff-hour",
                            args.nowcast_cutoff_hour,
                            "--late-high-hour",
                            args.nowcast_late_high_hour,
                            "--end",
                            cutoff.isoformat(),
                            "--min-samples",
                            args.min_samples,
                            "--model-version",
                            nowcast_version,
                            "--artifact",
                            nowcast_path,
                        ),
                        dry_run=args.dry_run,
                        env=child_env,
                    )
                if not args.dry_run:
                    _verified_nowcast(
                        store=store,
                        version=nowcast_version,
                        path=nowcast_path,
                        cutoff=cutoff,
                        base_model=args.nowcast_base_model,
                        lead=args.nowcast_lead,
                        cutoff_hour=args.nowcast_cutoff_hour,
                        late_high_hour=args.nowcast_late_high_hour,
                        min_samples=args.min_samples,
                    )
            except RuntimeError as exc:
                if args.require_nowcast:
                    print(f"nowcast refresh failed: {exc}", file=sys.stderr)
                    return 1
                print(
                    f"warning: nowcast refresh failed; keeping the last registered artifact: {exc}",
                    file=sys.stderr,
                )
            else:
                print(f"nowcast {nowcast_version} cutoff={cutoff}")

        for lead in range(1, args.horizon + 1):
            target = args.date + timedelta(days=lead - 1)
            component_paths: list[Path] = []
            for model in MODELS:
                version = _baseline_version(
                    model,
                    cutoff,
                    lead,
                    min_samples=args.min_samples,
                )
                path = ARTIFACT_DIR / f"{version}.json"
                component_paths.append(path)
                if store.model_version_sha256(version) is None:
                    _run(
                        _command(
                            sys.executable,
                            ROOT / "scripts" / "build_baseline_artifact.py",
                            "--model",
                            model,
                            "--lead",
                            lead,
                            "--end",
                            cutoff.isoformat(),
                            "--min-samples",
                            args.min_samples,
                            "--model-version",
                            version,
                            "--artifact",
                            path,
                        ),
                        dry_run=args.dry_run,
                        env=child_env,
                    )
                if not args.dry_run:
                    _verified_component(
                        store=store,
                        model=model,
                        version=version,
                        path=path,
                        cutoff=cutoff,
                        lead=lead,
                        min_samples=args.min_samples,
                    )

            bundle_version = _ensemble_version(
                cutoff,
                lead,
                min_samples=args.min_samples,
            )
            bundle_path = ARTIFACT_DIR / f"{bundle_version}.json"
            if store.model_version_sha256(bundle_version) is None:
                _run(
                    _command(
                        sys.executable,
                        ROOT / "scripts" / "build_ensemble_artifact.py",
                        "--components",
                        *component_paths,
                        "--model-version",
                        bundle_version,
                        "--artifact",
                        bundle_path,
                    ),
                    dry_run=args.dry_run,
                    env=child_env,
                )
            if not args.dry_run:
                _verified_bundle(
                    store=store,
                    version=bundle_version,
                    path=bundle_path,
                    cutoff=cutoff,
                    lead=lead,
                    min_samples=args.min_samples,
                )

            if args.build_only:
                print(f"build-only {bundle_version} target={target} lead={lead}")
                continue

            try:
                champion_version = (
                    None
                    if args.ignore_champion
                    else _champion_version(
                        store,
                        family=ENSEMBLE_MODEL_FAMILY,
                        lead_days=lead,
                    )
                )
            except RuntimeError as exc:
                print(f"champion error: {exc}")
                return 1
            run_version = champion_version or bundle_version
            calibration_entry = calibration_by_lead.get(lead)
            run_model = "ensemble"
            if calibration_entry is not None:
                calibration, calibration_path = calibration_entry
                run_version = calibration.model_version
                run_model = "ensemble+calibration"
            if not args.force:
                complete = (
                    _prediction_coverage_complete(
                        store,
                        target_date=target,
                        lead_days=lead,
                        model=run_model,
                        model_version=run_version,
                    )
                    if run_model == "ensemble+calibration"
                    else store.prediction_run_exists(
                        target_date=target,
                        model=run_model,
                        model_version=run_version,
                        lead_days=lead,
                    )
                )
                if complete:
                    print(f"skip existing prediction {run_version} target={target} lead={lead}")
                    continue
            inference_args: list[object] = [
                sys.executable,
                ROOT / "scripts" / "predict_brackets.py",
                "--target",
                target,
                "--lead",
                lead,
                "--shortlist",
                "--persist",
            ]
            if champion_version:
                print(
                    f"using champion {champion_version} target={target} lead={lead} "
                    f"(fresh bundle {bundle_version})",
                )
                inference_args.extend(
                    [
                        "--champion",
                        "--champion-family",
                        ENSEMBLE_MODEL_FAMILY,
                    ],
                )
            else:
                inference_args.extend(["--ensemble-artifact", bundle_path])
            if calibration_entry is not None:
                print(
                    f"using calibration {calibration_entry[0].model_version} "
                    f"target={target} lead={lead}",
                )
                inference_args.extend(
                    ["--calibration-artifact", calibration_entry[1]],
                )
            _run(
                _command(*inference_args),
                dry_run=args.dry_run,
                env=child_env,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
