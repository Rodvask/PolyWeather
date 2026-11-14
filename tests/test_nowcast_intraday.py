from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from polyweather.domain.stations import initial_stations
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore
from scripts.nowcast_intraday import (
    NowcastArtifact,
    _execute,
    _fill_command,
    _heartbeat_status,
    _locked_artifact,
    _persisted_run_id,
    _predict_command,
    _record_heartbeat,
    due_stations,
    prediction_deadline,
    prediction_is_late,
)

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def test_due_stations_waits_for_each_local_cutoff() -> None:
    stations = initial_stations()
    at_1955z = datetime(2026, 11, 10, 19, 55, tzinfo=UTC)
    assert due_stations(at_1955z, stations, cutoff_hour=15, window_hours=6) == []

    at_2005z = datetime(2026, 11, 10, 20, 5, tzinfo=UTC)
    due = due_stations(at_2005z, stations, cutoff_hour=15, window_hours=6)
    assert [station.icao for station, _target, _local in due] == ["KMIA"]
    assert due[0][1] == date(2026, 11, 10)
    assert due[0][2].hour == 15


def test_due_stations_covers_timezones_then_expires() -> None:
    stations = initial_stations()
    at_2305z = datetime(2026, 11, 10, 23, 5, tzinfo=UTC)
    due = due_stations(at_2305z, stations, cutoff_hour=15, window_hours=6)
    assert {station.icao for station, _target, _local in due} == {
        "KLAX",
        "KHOU",
        "KDEN",
        "KSEA",
        "KMIA",
    }

    after_window = datetime(2026, 11, 11, 5, 5, tzinfo=UTC)
    assert due_stations(after_window, stations, cutoff_hour=15, window_hours=6) == []


def test_due_stations_rejects_bad_options() -> None:
    with pytest.raises(ValueError):
        due_stations(
            datetime(2026, 11, 10, 20, 0),
            initial_stations(),
            cutoff_hour=15,
            window_hours=6,
        )
    with pytest.raises(ValueError):
        due_stations(
            datetime(2026, 11, 10, 20, 0, tzinfo=UTC),
            initial_stations(),
            cutoff_hour=24,
            window_hours=6,
        )
    with pytest.raises(ValueError):
        due_stations(
            datetime(2026, 11, 10, 20, 0, tzinfo=UTC),
            initial_stations(),
            cutoff_hour=15,
            window_hours=13,
        )


def test_predict_command_uses_registered_artifact_and_as_of() -> None:
    station = next(s for s in initial_stations() if s.icao == "KMIA")
    artifact = NowcastArtifact(
        model_version="nowcast-gfs-15h-2026-11-09",
        path=Path("/tmp/nowcast.json"),
        base_model="gfs_seamless",
        lead_days=1,
        cutoff_hour=15,
    )
    command = _predict_command(
        dsn="postgresql://example/db",
        artifact=artifact,
        station=station,
        target_date=date(2026, 11, 10),
        as_of=datetime(2026, 11, 10, 20, 5, tzinfo=UTC),
    )
    assert command[command.index("--station") + 1] == "KMIA"
    assert command[command.index("--lead") + 1] == "1"
    assert command[command.index("--nowcast-artifact") + 1] == "/tmp/nowcast.json"
    assert command[command.index("--as-of") + 1] == "2026-11-10T20:05:00+00:00"
    assert command[-1] == "--persist"
    assert "postgresql://example/db" in command


def test_persisted_run_id_parsing() -> None:
    assert _persisted_run_id("persisted run_id=42 rows=11") == 42
    assert _persisted_run_id("no predictions persisted") is None


def test_prediction_deadline_matches_scorer_grace() -> None:
    station = next(s for s in initial_stations() if s.icao == "KMIA")
    deadline = prediction_deadline(
        station,
        date(2026, 11, 10),
        cutoff_hour=15,
        grace_minutes=15,
    )

    assert deadline == datetime(2026, 11, 10, 20, 15, tzinfo=UTC)
    assert not prediction_is_late(
        datetime(2026, 11, 10, 20, 15, tzinfo=UTC),
        station,
        date(2026, 11, 10),
        cutoff_hour=15,
        grace_minutes=15,
    )
    assert prediction_is_late(
        datetime(2026, 11, 10, 20, 15, 1, tzinfo=UTC),
        station,
        date(2026, 11, 10),
        cutoff_hour=15,
        grace_minutes=15,
    )


def test_idle_heartbeat_does_not_clear_failures() -> None:
    assert _heartbeat_status(None) == "ok"
    assert _heartbeat_status("ok") == "ok"
    assert _heartbeat_status("degraded") == "degraded"
    assert _heartbeat_status("error") == "error"


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_idle_heartbeat_preserves_degraded_then_recovers() -> None:
    source = f"test_nowcast_heartbeat_{uuid4().hex}"
    failure_ts = datetime(2026, 11, 10, 20, 30, tzinfo=UTC)
    idle_ts = datetime(2026, 11, 10, 22, 0, tzinfo=UTC)
    recovery_ts = datetime(2026, 11, 11, 20, 5, tzinfo=UTC)
    try:
        with PostgresStore(str(TEST_DSN)) as store:
            store.record_health(source, last_ts=failure_ts, status="degraded")
            store.commit()

        assert _record_heartbeat(str(TEST_DSN), as_of=idle_ts, source=source) == "degraded"
        with PostgresStore(str(TEST_DSN)) as store:
            status, last_ts = store.conn.execute(
                "SELECT status, last_ts FROM data_health WHERE source = %s",
                (source,),
            ).fetchone()
        assert status == "degraded"
        assert last_ts == failure_ts

        with PostgresStore(str(TEST_DSN)) as store:
            store.record_health(source, last_ts=failure_ts, status="ok")
            store.commit()

        assert _record_heartbeat(str(TEST_DSN), as_of=recovery_ts, source=source) == "ok"
        with PostgresStore(str(TEST_DSN)) as store:
            status, last_ts = store.conn.execute(
                "SELECT status, last_ts FROM data_health WHERE source = %s",
                (source,),
            ).fetchone()
        assert status == "ok"
        assert last_ts == recovery_ts
    finally:
        with PostgresStore(str(TEST_DSN)) as store:
            store.conn.execute("DELETE FROM data_health WHERE source = %s", (source,))
            store.commit()


def test_fill_command_uses_latest_drift_by_default() -> None:
    command = _fill_command(42, use_drift=True, max_drift_age_days=3)
    assert command[command.index("--run-id") + 1] == "42"
    assert command[-1] == "3"
    assert "--drift-latest" in command
    assert command[command.index("--max-drift-age-days") + 1] == "3"

    without_drift = _fill_command(42, use_drift=False, max_drift_age_days=3)
    assert "--drift-latest" not in without_drift
    assert "--max-drift-age-days" not in without_drift


class _LockStore:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self.conn = self
        self._row = row
        self.params: tuple[object, ...] | None = None

    def execute(self, _query: str, params: tuple[object, ...]) -> _LockStore:
        self.params = params
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


def _write_lock(tmp_path: Path, sha: str) -> Path:
    artifact = tmp_path / "locked.json"
    artifact.write_text("{}")
    payload: dict[str, object] = {
        "schema_version": 1,
        "forward_start": "2026-11-10",
        "primary_model_version": "nowcast-lock",
        "models": [
            {
                "model_version": "nowcast-lock",
                "artifact_sha256": sha,
                "role": "primary",
            }
        ],
    }
    payload["manifest_sha256"] = payload_hash(payload)
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(payload))
    return path


def test_execute_persists_locked_track_before_live_fills(monkeypatch) -> None:
    station = next(s for s in initial_stations() if s.icao == "KMIA")
    target = date(2026, 11, 10)
    as_of = datetime(2026, 11, 10, 20, 5, tzinfo=UTC)
    live = NowcastArtifact(
        model_version="nowcast-live",
        path=Path("/tmp/live.json"),
        base_model="gfs_seamless",
        lead_days=1,
        cutoff_hour=15,
    )
    locked = NowcastArtifact(
        model_version="nowcast-locked",
        path=Path("/tmp/locked.json"),
        base_model="gfs_seamless",
        lead_days=1,
        cutoff_hour=15,
    )
    calls: list[tuple[str, bool]] = []

    class _Store:
        def __init__(self, _dsn: str) -> None:
            pass

        def __enter__(self) -> _Store:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def _fake_ensure(**kwargs: object) -> tuple[bool, bool, bool]:
        artifact = kwargs["artifact"]
        assert isinstance(artifact, NowcastArtifact)
        calls.append((artifact.model_version, bool(kwargs["fills"])))
        if artifact is live:
            raise RuntimeError("live fills failed")
        return False, False, True

    monkeypatch.setattr("scripts.nowcast_intraday.PostgresStore", _Store)
    monkeypatch.setattr(
        "scripts.nowcast_intraday.initial_stations",
        lambda: [station],
    )
    monkeypatch.setattr(
        "scripts.nowcast_intraday.due_stations",
        lambda *_args, **_kwargs: [(station, target, as_of)],
    )
    monkeypatch.setattr(
        "scripts.nowcast_intraday._latest_artifact",
        lambda *_args, **_kwargs: live,
    )
    monkeypatch.setattr(
        "scripts.nowcast_intraday._locked_artifact",
        lambda *_args, **_kwargs: locked,
    )
    monkeypatch.setattr(
        "scripts.nowcast_intraday._ensure_prediction",
        _fake_ensure,
    )

    with pytest.raises(RuntimeError, match="live fills failed"):
        _execute(
            dsn="postgresql://example/db",
            as_of=as_of,
            cutoff_hour=15,
            window_hours=6,
            grace_minutes=15,
            timeout=1,
            fills=True,
            use_drift=False,
            max_drift_age_days=0,
            dry_run=True,
            forward_lock=Path("/tmp/lock.json"),
        )

    assert calls == [("nowcast-locked", False), ("nowcast-live", True)]


def test_locked_artifact_pins_registered_primary(tmp_path: Path) -> None:
    sha = "abc123"
    lock_path = _write_lock(tmp_path, sha)
    artifact_path = tmp_path / "locked.json"
    row = (
        str(artifact_path),
        sha,
        {"base_model": "gfs_seamless", "lead_days": 1, "cutoff_hour": 15},
        date(2026, 11, 9),
    )
    store = _LockStore(row)
    artifact = _locked_artifact(
        store,  # type: ignore[arg-type]
        lock_path=lock_path,
        target_date=date(2026, 11, 14),
        cutoff_hour=15,
    )
    assert artifact is not None
    assert artifact.model_version == "nowcast-lock"
    assert artifact.lead_days == 1
    assert artifact.cutoff_hour == 15
    assert store.params == ("nowcast-lock",)

    assert (
        _locked_artifact(
            store,  # type: ignore[arg-type]
            lock_path=lock_path,
            target_date=date(2026, 11, 9),
            cutoff_hour=15,
        )
        is None
    )


def test_locked_artifact_rejects_registry_sha_mismatch(tmp_path: Path) -> None:
    lock_path = _write_lock(tmp_path, "expected")
    row = (
        str(tmp_path / "locked.json"),
        "different",
        {"base_model": "gfs_seamless", "lead_days": 1, "cutoff_hour": 15},
        date(2026, 11, 9),
    )
    with pytest.raises(ValueError, match="SHA does not match lock"):
        _locked_artifact(
            _LockStore(row),  # type: ignore[arg-type]
            lock_path=lock_path,
            target_date=date(2026, 11, 14),
            cutoff_hour=15,
        )
