#!/usr/bin/env python
"""Generate shortlist nowcast predictions at each station's local cutoff.

The daily shadow cycle runs at 12:00 UTC, before the 15:00 local METAR cutoff
for US stations. This scheduler fills that gap: a frequent timer invokes it,
and for every shortlist station whose local clock is inside the configured
window it persists one nowcast prediction run and its shadow decisions.

The persistence window is deliberately wider than the scorer's grace. A tick
after ``cutoff + grace_minutes`` is rejected without persisting an ineligible
primary run; if no eligible run already exists, the cycle records degraded
health and exits non-zero. Shadow fills apply the latest PIT drift snapshot by
default (``--no-drift`` opts out). For targets at or after the forward lock's
``forward_start`` it also persists the lock's primary version as a separate
evaluation run without fills, so the live auto-learning track does not
contaminate the pre-registered blind track. With ``--challenger-floor`` it
additionally registers and persists an epsilon-floored challenger derived from
the live artifact (same residual groups, ``max(count/N, eps)`` ladder, own
``model_version``) without fills; that track is off by default. It never places
orders. The registered nowcast artifact must satisfy ``data_cutoff < target_date``
and carry the configured local cutoff hour.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

from polyweather.domain.predictions import ModelVersion
from polyweather.domain.stations import StationSpec, initial_stations
from polyweather.models.artifacts import load_model_artifact, resolve_artifact_path
from polyweather.models.challenger_artifacts import (
    challenger_model_version,
    write_challenger_artifact,
)
from polyweather.models.evaluation import local_decision_cutoff
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_FORWARD_LOCK = ROOT / "docs" / "forward-lock-2026-11-14.json"
ARTIFACT_DIR = ROOT / "artifacts" / "models"
LOCK_NAME = "polyweather-nowcast-intraday"
HEALTH_SOURCE = "nowcast_scheduler"
MODEL_FAMILY = "metar_nowcast_empirical_residual"
DEFAULT_GRACE_MINUTES = 15
RUN_ID_RE = re.compile(r"persisted run_id=(\d+)")

log = logging.getLogger("nowcast_intraday")


@dataclass(frozen=True)
class NowcastArtifact:
    model_version: str
    path: Path
    base_model: str
    lead_days: int
    cutoff_hour: int


def due_stations(
    now: datetime,
    stations: tuple[StationSpec, ...],
    *,
    cutoff_hour: int,
    window_hours: int,
) -> list[tuple[StationSpec, date, datetime]]:
    """Return stations whose local clock is in [cutoff, cutoff + window)."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if not 0 <= cutoff_hour <= 23:
        raise ValueError("cutoff_hour must be in 0..23")
    if not 1 <= window_hours <= 12:
        raise ValueError("window_hours must be in 1..12")
    start_minute = cutoff_hour * 60
    end_minute = start_minute + window_hours * 60
    due: list[tuple[StationSpec, date, datetime]] = []
    for station in stations:
        local_now = now.astimezone(ZoneInfo(station.timezone))
        minute = local_now.hour * 60 + local_now.minute
        if start_minute <= minute < end_minute:
            due.append((station, local_now.date(), local_now))
    return due


def prediction_deadline(
    station: StationSpec,
    target_date: date,
    *,
    cutoff_hour: int,
    grace_minutes: int,
) -> datetime:
    """Return the latest as-of the scorer accepts for this station."""
    return local_decision_cutoff(
        target_date,
        station.timezone,
        cutoff_hour=cutoff_hour,
        grace_minutes=grace_minutes,
    )


def prediction_is_late(
    as_of: datetime,
    station: StationSpec,
    target_date: date,
    *,
    cutoff_hour: int,
    grace_minutes: int,
) -> bool:
    """Return True when a run started after the scorer's grace window."""
    return as_of > prediction_deadline(
        station,
        target_date,
        cutoff_hour=cutoff_hour,
        grace_minutes=grace_minutes,
    )


def _artifact_from_row(
    model_version: str,
    artifact_path: str,
    config: dict[str, object],
    *,
    cutoff_hour: int,
) -> NowcastArtifact | None:
    path = resolve_artifact_path(artifact_path)
    if not path.is_file():
        log.error("registered nowcast artifact is missing: %s", path)
        return None
    try:
        base_model = str(config.get("base_model") or config.get("model") or "")
        lead_days = int(config["lead_days"])
        artifact_cutoff = int(config["cutoff_hour"])
    except (KeyError, TypeError, ValueError):
        log.error("artifact %s has invalid nowcast config", model_version)
        return None
    if not base_model or lead_days < 1 or artifact_cutoff != cutoff_hour:
        log.error("artifact %s does not match cutoff/lead requirements", model_version)
        return None
    return NowcastArtifact(
        model_version=str(model_version),
        path=path,
        base_model=base_model,
        lead_days=lead_days,
        cutoff_hour=artifact_cutoff,
    )


def _latest_artifact(
    store: PostgresStore,
    *,
    target_date: date,
    cutoff_hour: int,
) -> NowcastArtifact | None:
    row = store.conn.execute(
        """
        SELECT model_version, artifact_path, config
        FROM model_versions
        WHERE model_family = %s
          AND (config->>'cutoff_hour')::int = %s
          AND data_cutoff < %s
        ORDER BY data_cutoff DESC, model_version DESC
        LIMIT 1
        """,
        (MODEL_FAMILY, cutoff_hour, target_date),
    ).fetchone()
    if not row:
        return None
    model_version, artifact_path, config = row
    return _artifact_from_row(
        str(model_version),
        str(artifact_path),
        config,
        cutoff_hour=cutoff_hour,
    )


def _locked_artifact(
    store: PostgresStore,
    *,
    lock_path: Path,
    target_date: date,
    cutoff_hour: int,
) -> NowcastArtifact | None:
    """Resolve the forward-lock primary for dates inside the blind holdout.

    The live scheduler keeps training on new labels; the lock must still receive
    one prediction per station so ``evaluate_predictions --forward-lock`` has a
    complete pre-registered track. Returns ``None`` before the lock start.
    """
    payload = json.loads(lock_path.read_text())
    if not isinstance(payload, dict):
        raise ValueError("forward lock must be a JSON object")
    declared = payload.pop("manifest_sha256", None)
    if not declared or declared != payload_hash(payload):
        raise ValueError("forward manifest SHA-256 does not match its contents")
    forward_start = date.fromisoformat(str(payload["forward_start"]))
    if target_date < forward_start:
        return None
    primary_version = str(payload["primary_model_version"])
    models = payload.get("models")
    if not isinstance(models, list):
        raise ValueError("forward lock models must be a list")
    primary_entry = next(
        (
            model
            for model in models
            if isinstance(model, dict) and model.get("model_version") == primary_version
        ),
        None,
    )
    if primary_entry is None:
        raise ValueError(f"forward lock has no primary {primary_version!r}")
    expected_sha = str(primary_entry.get("artifact_sha256") or "")
    row = store.conn.execute(
        """
        SELECT artifact_path, artifact_sha256, config, data_cutoff
        FROM model_versions
        WHERE model_version = %s
        """,
        (primary_version,),
    ).fetchone()
    if row is None:
        raise ValueError(f"forward primary {primary_version!r} is not registered")
    artifact_path, artifact_sha, config, data_cutoff = row
    if not expected_sha or str(artifact_sha) != expected_sha:
        raise ValueError(f"forward primary {primary_version!r} SHA does not match lock")
    if data_cutoff >= target_date:
        raise ValueError(
            f"forward primary cutoff {data_cutoff} is not before {target_date}",
        )
    artifact = _artifact_from_row(
        primary_version,
        str(artifact_path),
        config,
        cutoff_hour=cutoff_hour,
    )
    if artifact is None:
        raise ValueError(f"forward primary {primary_version!r} is unusable")
    return artifact


def _challenger_artifact(
    store: PostgresStore,
    *,
    artifact: NowcastArtifact,
    ladder_floor: float,
    artifact_dir: Path,
    cutoff_hour: int,
    register: bool,
) -> NowcastArtifact | None:
    """Resolve the epsilon-floored challenger derived from ``artifact``.

    The challenger keeps the source artifact's residual groups and point-in-time
    ``data_cutoff``; only the ladder floor differs. It is registered as its own
    model version before the first target it predicts, and an already registered
    version is reused so the scheduler never rewrites it. ``register=False``
    describes the version without writing an artifact or a registry row.
    """
    version = challenger_model_version(artifact.model_version, ladder_floor)
    path = artifact_dir / f"{version}.json"
    row = store.conn.execute(
        """
        SELECT artifact_path, config
        FROM model_versions
        WHERE model_version = %s
        """,
        (version,),
    ).fetchone()
    if row is not None:
        return _artifact_from_row(
            version,
            str(row[0]),
            dict(row[1]),
            cutoff_hour=cutoff_hour,
        )
    if not register:
        return NowcastArtifact(
            model_version=version,
            path=path,
            base_model=artifact.base_model,
            lead_days=artifact.lead_days,
            cutoff_hour=artifact.cutoff_hour,
        )
    try:
        source = load_model_artifact(artifact.path, allowed_families=(MODEL_FAMILY,))
        built = write_challenger_artifact(
            source,
            path=path,
            ladder_floor=ladder_floor,
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.error(
            "cannot derive challenger %s from %s: %s",
            version,
            artifact.path,
            exc,
        )
        return None
    store.record_model_version(
        ModelVersion(
            model_version=built.model_version,
            model_family=built.model_family,
            data_cutoff=built.data_cutoff,
            config_hash=payload_hash(built.config),
            config=built.config,
            artifact_path=str(path),
            artifact_sha256=built.sha256,
        ),
    )
    store.commit()
    log.info(
        "registered challenger %s cutoff=%s sha=%s",
        built.model_version,
        built.data_cutoff,
        built.sha256,
    )
    return NowcastArtifact(
        model_version=built.model_version,
        path=path,
        base_model=artifact.base_model,
        lead_days=artifact.lead_days,
        cutoff_hour=artifact.cutoff_hour,
    )


def _already_predicted(
    store: PostgresStore,
    *,
    station_id: str,
    target_date: date,
    model_version: str,
) -> bool:
    row = store.conn.execute(
        """
        SELECT 1
        FROM prediction_runs r
        JOIN bracket_predictions p ON p.run_id = r.run_id
        WHERE p.station_id = %s
          AND r.target_date = %s
          AND r.model_version = %s
        LIMIT 1
        """,
        (station_id, target_date, model_version),
    ).fetchone()
    return row is not None


def _has_eligible_run(
    store: PostgresStore,
    *,
    station_id: str,
    target_date: date,
    model_version: str,
    deadline: datetime,
) -> bool:
    row = store.conn.execute(
        """
        SELECT 1
        FROM prediction_runs r
        JOIN bracket_predictions p ON p.run_id = r.run_id
        WHERE p.station_id = %s
          AND r.target_date = %s
          AND r.model_version = %s
          AND r.as_of <= %s
        LIMIT 1
        """,
        (station_id, target_date, model_version, deadline),
    ).fetchone()
    return row is not None


def _predict_command(
    *,
    dsn: str,
    artifact: NowcastArtifact,
    station: StationSpec,
    target_date: date,
    as_of: datetime,
    ladder_floor: float | None = None,
) -> list[str]:
    command = [
        sys.executable,
        str(ROOT / "scripts" / "predict_brackets.py"),
        "--dsn",
        dsn,
        "--model",
        artifact.base_model,
        "--target",
        target_date.isoformat(),
        "--lead",
        str(artifact.lead_days),
        "--station",
        station.icao,
        "--as-of",
        as_of.isoformat(),
        "--nowcast-artifact",
        str(artifact.path),
    ]
    if ladder_floor is not None:
        command.extend(["--ladder-floor", f"{ladder_floor:g}"])
    command.append("--persist")
    return command


def _fill_command(
    run_id: int,
    *,
    use_drift: bool,
    max_drift_age_days: int,
) -> list[str]:
    command = [
        sys.executable,
        str(ROOT / "scripts" / "shadow_fills.py"),
        "--run-id",
        str(run_id),
        "--persist",
    ]
    if use_drift:
        command.extend(
            [
                "--drift-latest",
                "--max-drift-age-days",
                str(max_drift_age_days),
            ]
        )
    return command


def _run(command: list[str], *, dsn: str, timeout: float) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": dsn}
    return subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout or None,
        check=False,
    )


def _persisted_run_id(stdout: str) -> int | None:
    match = RUN_ID_RE.search(stdout)
    return int(match.group(1)) if match else None


def _ensure_prediction(
    *,
    store: PostgresStore,
    dsn: str,
    artifact: NowcastArtifact,
    station: StationSpec,
    target_date: date,
    local_now: datetime,
    as_of: datetime,
    cutoff_hour: int,
    grace_minutes: int,
    timeout: float,
    fills: bool,
    use_drift: bool,
    max_drift_age_days: int,
    dry_run: bool,
    challenger_floor: float | None = None,
) -> tuple[bool, bool, bool]:
    """Ensure one station has an eligible prediction. Return (failed, late, ran)."""
    deadline = prediction_deadline(
        station,
        target_date,
        cutoff_hour=cutoff_hour,
        grace_minutes=grace_minutes,
    )
    if prediction_is_late(
        as_of,
        station,
        target_date,
        cutoff_hour=cutoff_hour,
        grace_minutes=grace_minutes,
    ):
        if _has_eligible_run(
            store,
            station_id=station.station_id,
            target_date=target_date,
            model_version=artifact.model_version,
            deadline=deadline,
        ):
            log.info(
                "%s already has an eligible nowcast run for %s; skipping late tick",
                station.icao,
                artifact.model_version,
            )
            return False, False, False
        log.error(
            "%s nowcast would be late: as_of=%s deadline=%s; "
            "not persisting an ineligible run for %s",
            station.icao,
            as_of.isoformat(),
            deadline.isoformat(),
            artifact.model_version,
        )
        return False, True, False
    if _already_predicted(
        store,
        station_id=station.station_id,
        target_date=target_date,
        model_version=artifact.model_version,
    ):
        log.info(
            "%s already has a %s run; skipping",
            station.icao,
            artifact.model_version,
        )
        return False, False, False
    command = _predict_command(
        dsn=dsn,
        artifact=artifact,
        station=station,
        target_date=target_date,
        as_of=as_of,
        ladder_floor=challenger_floor,
    )
    if dry_run:
        print(
            f"DRY-RUN {station.icao} local={local_now.isoformat()} "
            f"target={target_date} version={artifact.model_version} "
            f"command={' '.join(command)}",
        )
        return False, False, False
    log.info(
        "%s local %s: running nowcast %s",
        station.icao,
        local_now.isoformat(),
        artifact.model_version,
    )
    try:
        result = _run(command, dsn=dsn, timeout=timeout)
    except subprocess.TimeoutExpired:
        log.error("%s nowcast timed out after %.0fs", station.icao, timeout)
        return True, False, False
    if result.stdout.strip():
        log.info("%s predict stdout:\n%s", station.icao, result.stdout.rstrip())
    if result.stderr.strip():
        log.warning("%s predict stderr:\n%s", station.icao, result.stderr.rstrip())
    if result.returncode != 0:
        log.error("%s nowcast failed with exit %s", station.icao, result.returncode)
        return True, False, False
    run_id = _persisted_run_id(result.stdout)
    if run_id is None:
        log.error("%s nowcast produced no persisted run_id", station.icao)
        return True, False, False
    if fills:
        try:
            fill = _run(
                _fill_command(
                    run_id,
                    use_drift=use_drift,
                    max_drift_age_days=max_drift_age_days,
                ),
                dsn=dsn,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            log.error("%s shadow fills timed out for run_id=%s", station.icao, run_id)
            return True, False, True
        if fill.stdout.strip():
            log.info("%s fills stdout:\n%s", station.icao, fill.stdout.rstrip())
        if fill.stderr.strip():
            log.warning("%s fills stderr:\n%s", station.icao, fill.stderr.rstrip())
        if fill.returncode != 0:
            log.error(
                "%s shadow fills failed with exit %s for run_id=%s",
                station.icao,
                fill.returncode,
                run_id,
            )
            return True, False, True
    return False, False, True


def _acquire_lock(dsn: str) -> psycopg.Connection | None:
    try:
        conn = psycopg.connect(dsn, autocommit=True)
    except psycopg.Error:
        log.exception("cannot connect to Postgres to acquire scheduler lock")
        return None
    row = conn.execute(
        "SELECT pg_try_advisory_lock(hashtext(%s))",
        (LOCK_NAME,),
    ).fetchone()
    if not row or not row[0]:
        conn.close()
        log.info("another nowcast scheduler holds the advisory lock; skipping")
        return None
    return conn


def _release_lock(conn: psycopg.Connection) -> None:
    try:
        conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (LOCK_NAME,))
    finally:
        conn.close()


def _heartbeat_status(previous_status: str | None) -> str:
    """Return the status a no-due heartbeat may publish.

    A degraded/error scheduler must stay visible until a cycle with a
    verifiable eligible run succeeds; an idle tick must not mask it.
    """
    if previous_status is None or previous_status == "ok":
        return "ok"
    return previous_status


def _record_heartbeat(dsn: str, *, as_of: datetime, source: str = HEALTH_SOURCE) -> str:
    """Publish an idle heartbeat without clearing a prior failure."""
    try:
        with PostgresStore(dsn) as store:
            row = store.conn.execute(
                "SELECT status, last_ts FROM data_health WHERE source = %s",
                (source,),
            ).fetchone()
            previous_status = None if row is None else str(row[0])
            previous_last_ts = None if row is None else row[1]
            status = _heartbeat_status(previous_status)
            last_ts = as_of if status == "ok" else previous_last_ts
            if status != "ok":
                log.warning(
                    "idle heartbeat preserves scheduler status=%s since %s",
                    status,
                    last_ts,
                )
            store.record_health(source, last_ts=last_ts, status=status)
            store.commit()
            return status
    except Exception:
        log.exception("cannot record scheduler heartbeat")
        return "error"


def _record_health(dsn: str, *, status: str, last_ts: datetime | None) -> None:
    try:
        with PostgresStore(dsn) as store:
            if status != "ok":
                row = store.conn.execute(
                    "SELECT last_ts FROM data_health WHERE source = %s",
                    (HEALTH_SOURCE,),
                ).fetchone()
                if row:
                    last_ts = row[0]
            store.record_health(HEALTH_SOURCE, last_ts=last_ts, status=status)
            store.commit()
    except Exception:
        log.exception("cannot record scheduler health")


def _execute(
    *,
    dsn: str,
    as_of: datetime,
    cutoff_hour: int,
    window_hours: int,
    grace_minutes: int,
    timeout: float,
    fills: bool,
    use_drift: bool,
    max_drift_age_days: int,
    dry_run: bool,
    forward_lock: Path | None = None,
    challenger_floor: float | None = None,
) -> bool:
    lock = None if dry_run else _acquire_lock(dsn)
    if lock is None and not dry_run:
        return False
    try:
        stations = initial_stations()
        due = due_stations(
            as_of,
            stations,
            cutoff_hour=cutoff_hour,
            window_hours=window_hours,
        )
        if not due:
            log.info(
                "no station is in the %02d:00 local +%dh window at %s",
                cutoff_hour,
                window_hours,
                as_of.isoformat(),
            )
            # Heartbeat: the timer is alive even when no station is due. The
            # 26 h health threshold still catches a stopped timer, but an idle
            # tick must not clear a prior degraded/error status.
            if not dry_run:
                _record_heartbeat(dsn, as_of=as_of)
            return True

        with PostgresStore(dsn) as store:
            targets = {target for _station, target, _local in due}
            if len(targets) != 1:
                log.error("stations span multiple local dates: %s", sorted(targets))
                return False
            target_date = targets.pop()
            artifact = _latest_artifact(
                store,
                target_date=target_date,
                cutoff_hour=cutoff_hour,
            )
            if artifact is None:
                log.error(
                    "no registered nowcast artifact with cutoff_hour=%s and PIT before %s",
                    cutoff_hour,
                    target_date,
                )
                return False
            log.info(
                "nowcast target=%s artifact=%s stations=%s",
                target_date,
                artifact.model_version,
                ",".join(station.icao for station, _target, _local in due),
            )

            failed = False
            locked_artifact: NowcastArtifact | None = None
            if forward_lock is not None:
                try:
                    locked_artifact = _locked_artifact(
                        store,
                        lock_path=forward_lock,
                        target_date=target_date,
                        cutoff_hour=cutoff_hour,
                    )
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    log.error("forward lock unavailable for %s: %s", target_date, exc)
                    failed = True
                if (
                    locked_artifact is not None
                    and locked_artifact.model_version == artifact.model_version
                ):
                    locked_artifact = None
                if locked_artifact is not None:
                    log.info(
                        "forward primary target=%s artifact=%s",
                        target_date,
                        locked_artifact.model_version,
                    )

            challenger_artifact: NowcastArtifact | None = None
            if challenger_floor is not None:
                challenger_artifact = _challenger_artifact(
                    store,
                    artifact=artifact,
                    ladder_floor=challenger_floor,
                    artifact_dir=ARTIFACT_DIR,
                    cutoff_hour=cutoff_hour,
                    register=not dry_run,
                )
                if challenger_artifact is None:
                    failed = True
                else:
                    log.info(
                        "challenger target=%s artifact=%s floor=%s",
                        target_date,
                        challenger_artifact.model_version,
                        f"{challenger_floor:g}",
                    )

            ran = 0
            late = 0
            for artifact_to_run, run_fills in (
                (locked_artifact, False),
                (artifact, fills),
                (challenger_artifact, False),
            ):
                if artifact_to_run is None:
                    continue
                for station, station_target, local_now in due:
                    station_failed, station_late, station_ran = _ensure_prediction(
                        store=store,
                        dsn=dsn,
                        artifact=artifact_to_run,
                        station=station,
                        target_date=station_target,
                        local_now=local_now,
                        as_of=as_of,
                        cutoff_hour=cutoff_hour,
                        grace_minutes=grace_minutes,
                        timeout=timeout,
                        fills=run_fills,
                        use_drift=use_drift,
                        max_drift_age_days=max_drift_age_days,
                        dry_run=dry_run,
                        challenger_floor=(
                            challenger_floor if artifact_to_run is challenger_artifact else None
                        ),
                    )
                    failed = failed or station_failed
                    late += int(station_late)
                    ran += int(station_ran)
            if dry_run:
                return True
            status = "error" if failed else "degraded" if late else "ok"
            _record_health(
                dsn,
                status=status,
                last_ts=as_of if status == "ok" else None,
            )
            log.info(
                "nowcast cycle finished: ran=%d failed=%s late=%d status=%s",
                ran,
                failed,
                late,
                status,
            )
            return not failed and not late
    finally:
        if lock is not None:
            _release_lock(lock)


def _parse_as_of(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--as-of must be ISO-8601") from exc
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("--as-of must include a timezone")
    return parsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--cutoff-hour", type=int, default=15)
    parser.add_argument(
        "--window-hours",
        type=int,
        default=6,
        help="run between local cutoff and cutoff + this many hours (default: 6)",
    )
    parser.add_argument("--as-of", type=_parse_as_of, default=None)
    parser.add_argument(
        "--grace-minutes",
        type=int,
        default=DEFAULT_GRACE_MINUTES,
        help="scorer grace after the local cutoff (default: 15)",
    )
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--no-fills", dest="fills", action="store_false")
    parser.add_argument(
        "--no-drift",
        action="store_true",
        help="do not apply the latest drift report to nowcast shadow fills",
    )
    parser.add_argument(
        "--max-drift-age-days",
        type=int,
        default=3,
        help="maximum drift report age versus run as_of (default: 3)",
    )
    parser.add_argument("--once", action="store_true", help="accepted for cron/systemd")
    parser.add_argument(
        "--forward-lock",
        type=Path,
        default=DEFAULT_FORWARD_LOCK,
        help=(
            "also persist the lock's primary version for the blind forward "
            "holdout (default: active epoch manifest)"
        ),
    )
    parser.add_argument(
        "--no-forward-lock",
        action="store_true",
        help="do not persist the forward-lock primary alongside the live model",
    )
    parser.add_argument(
        "--challenger-floor",
        type=float,
        default=None,
        help=(
            "also register and persist the epsilon-floored challenger derived "
            "from the live artifact (default: off); the challenger uses "
            "max(count/N, floor) with no pseudo-count, persists no fills and is "
            "scored under its own model_version"
        ),
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if not 0 <= args.cutoff_hour <= 23:
        parser.error("--cutoff-hour must be in 0..23")
    if not 1 <= args.window_hours <= 12:
        parser.error("--window-hours must be in 1..12")
    if args.grace_minutes < 0:
        parser.error("--grace-minutes must be non-negative")
    if args.timeout < 0:
        parser.error("--timeout must be non-negative")
    if args.max_drift_age_days < 0:
        parser.error("--max-drift-age-days must be non-negative")
    if args.challenger_floor is not None and not 0.0 < args.challenger_floor < 1.0:
        parser.error("--challenger-floor must be in (0, 1)")
    as_of = args.as_of or datetime.now(UTC)
    ok = _execute(
        dsn=args.dsn,
        as_of=as_of,
        cutoff_hour=args.cutoff_hour,
        window_hours=args.window_hours,
        grace_minutes=args.grace_minutes,
        timeout=args.timeout,
        fills=args.fills,
        use_drift=not args.no_drift,
        max_drift_age_days=args.max_drift_age_days,
        dry_run=args.dry_run,
        forward_lock=None if args.no_forward_lock else args.forward_lock,
        challenger_floor=args.challenger_floor,
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
