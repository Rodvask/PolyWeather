from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from polyweather.domain.models import SettlementStatistic
from polyweather.models.artifacts import (
    NOWCAST_MODEL_FAMILY,
    write_model_artifact,
)
from polyweather.models.baseline import ForecastSample, fit_residuals
from polyweather.storage import payload_hash
from scripts.daily_refresh import (
    _champion_version,
    _forward_start,
    _latest_calibration_version,
    _load_calibration,
    _nowcast_version,
    _prediction_coverage_complete,
    _verified_nowcast,
)


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self.rows[0] if self.rows else None


class _Conn:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.params: tuple[object, ...] | None = None

    def execute(self, _query: str, params: tuple[object, ...]) -> _Cursor:
        self.params = params
        return _Cursor(self.rows)


class _Store:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.conn = _Conn(rows)


class _CoverageConn:
    def __init__(self, store: _CoverageStore) -> None:
        self.store = store

    def execute(
        self,
        query: str,
        params: tuple[object, ...],
    ) -> _Cursor:
        if "FROM prediction_runs" in query:
            target, model, lead = params[:3]
            version = params[3] if len(params) == 4 else None
            runs = [
                run
                for run in self.store.runs
                if run[1] == model
                and run[2] == lead
                and (version is None or run[3] == version)
            ]
            if not runs:
                return _Cursor([])
            return _Cursor([(max(runs, key=lambda run: run[0])[0],)])
        if "FROM bracket_predictions" in query:
            run_id = int(params[0])
            return _Cursor(
                [
                    (station, statistic)
                    for station, statistic in sorted(self.store.keys[run_id])
                ],
            )
        raise AssertionError(f"unexpected query: {query}")


class _CoverageStore:
    def __init__(self) -> None:
        self.runs: list[tuple[int, str, int, str]] = []
        self.keys: dict[int, set[tuple[str, str]]] = {}
        self.conn = _CoverageConn(self)

    def add(
        self,
        run_id: int,
        model: str,
        lead: int,
        version: str,
        keys: set[tuple[str, str]],
    ) -> None:
        self.runs.append((run_id, model, lead, version))
        self.keys[run_id] = set(keys)


def test_calibration_candidate_requires_base_coverage() -> None:
    store = _CoverageStore()
    store.add(
        1,
        "ensemble",
        1,
        "base-v1",
        {("KAAA", "highest"), ("KBBB", "highest")},
    )
    store.add(2, "ensemble+calibration", 1, "cal-v1", {("KAAA", "highest")})
    assert not _prediction_coverage_complete(
        store,  # type: ignore[arg-type]
        target_date=date(2026, 11, 11),
        lead_days=1,
        model="ensemble+calibration",
        model_version="cal-v1",
    )
    store.keys[2].add(("KBBB", "highest"))
    assert _prediction_coverage_complete(
        store,  # type: ignore[arg-type]
        target_date=date(2026, 11, 11),
        lead_days=1,
        model="ensemble+calibration",
        model_version="cal-v1",
    )


def test_champion_version_reads_scoped_route() -> None:
    store = _Store([("champion-v1",)])
    version = _champion_version(
        store,  # type: ignore[arg-type]
        family="equal_weight_residual_ensemble",
        lead_days=2,
    )
    assert version == "champion-v1"
    assert store.conn.params == ("equal_weight_residual_ensemble", 2)


def test_champion_version_none_falls_back() -> None:
    assert (
        _champion_version(
            _Store([]),  # type: ignore[arg-type]
            family="equal_weight_residual_ensemble",
            lead_days=1,
        )
        is None
    )


def test_champion_version_rejects_duplicate_scope() -> None:
    with pytest.raises(RuntimeError, match="multiple champions"):
        _champion_version(
            _Store([("a",), ("b",)]),  # type: ignore[arg-type]
            family="equal_weight_residual_ensemble",
            lead_days=1,
        )


def test_nowcast_version_is_stable_and_sortable() -> None:
    assert (
        _nowcast_version(
            date(2026, 11, 12),
            "gfs_seamless",
            1,
            15,
        )
        == "nowcast-15-2026-11-12-gfs_seamless-lead1"
    )


class _ArtifactStore:
    def __init__(self, sha256: str | None) -> None:
        self.sha256 = sha256

    def model_version_sha256(self, _version: str) -> str | None:
        return self.sha256


def test_verified_nowcast_accepts_registered_artifact(tmp_path) -> None:
    sample = ForecastSample(
        station_id="KLAX",
        date_local=date(2026, 11, 10),
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        forecast_f=Decimal("70"),
        observed_f=Decimal("71"),
    )
    model = fit_residuals([sample], min_samples=1, seasonal=False)
    config = {
        "model": "gfs_seamless",
        "base_model": "gfs_seamless",
        "model_version": "nowcast-v1",
        "model_family": NOWCAST_MODEL_FAMILY,
        "lead_days": 1,
        "cutoff_hour": 15,
        "late_high_hour": 15,
        "min_samples": 1,
    }
    path = tmp_path / "nowcast.json"
    sha256 = write_model_artifact(
        path,
        model=model,
        model_version="nowcast-v1",
        data_cutoff=date(2026, 11, 10),
        config=config,
        model_family=NOWCAST_MODEL_FAMILY,
    )

    _verified_nowcast(
        store=_ArtifactStore(sha256),  # type: ignore[arg-type]
        version="nowcast-v1",
        path=path,
        cutoff=date(2026, 11, 12),
        base_model="gfs_seamless",
        lead=1,
        cutoff_hour=15,
        late_high_hour=15,
        min_samples=1,
    )


def test_verified_nowcast_rejects_future_cutoff(tmp_path) -> None:
    sample = ForecastSample(
        station_id="KLAX",
        date_local=date(2026, 11, 12),
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        forecast_f=Decimal("70"),
        observed_f=Decimal("71"),
    )
    model = fit_residuals([sample], min_samples=1, seasonal=False)
    config = {
        "model": "gfs_seamless",
        "model_family": NOWCAST_MODEL_FAMILY,
        "lead_days": 1,
        "cutoff_hour": 15,
        "late_high_hour": 15,
        "min_samples": 1,
    }
    path = tmp_path / "nowcast.json"
    sha256 = write_model_artifact(
        path,
        model=model,
        model_version="nowcast-v1",
        data_cutoff=date(2026, 11, 12),
        config=config,
        model_family=NOWCAST_MODEL_FAMILY,
    )

    with pytest.raises(RuntimeError, match="cutoff=.* > requested"):
        _verified_nowcast(
            store=_ArtifactStore(sha256),  # type: ignore[arg-type]
            version="nowcast-v1",
            path=path,
            cutoff=date(2026, 11, 11),
            base_model="gfs_seamless",
            lead=1,
            cutoff_hour=15,
            late_high_hour=15,
            min_samples=1,
        )


def test_load_calibration_validates_scope_and_version(tmp_path) -> None:
    from polyweather.models.calibrate import IsotonicCalibrator
    from polyweather.models.calibration_artifacts import write_calibration_artifact
    from polyweather.models.ensemble_artifacts import ENSEMBLE_MODEL_FAMILY

    config = {
        "base_model_family": ENSEMBLE_MODEL_FAMILY,
        "base_models": ["gfs_seamless", "ecmwf_ifs025", "icon_seamless"],
        "lead_days": 1,
    }
    path = tmp_path / "calibration.json"
    write_calibration_artifact(
        path,
        calibrator=IsotonicCalibrator((0.5,), (0.5,)),
        model_version="calibration-test",
        data_cutoff=date(2026, 11, 8),
        config=config,
    )
    lead, artifact, valid_path = _load_calibration(
        path,
        expected_lead=1,
        expected_version="calibration-test",
    )
    assert lead == 1
    assert artifact.model_version == "calibration-test"
    assert valid_path == path
    with pytest.raises(ValueError, match="expected 2"):
        _load_calibration(path, expected_lead=2)
    with pytest.raises(ValueError, match="registry other"):
        _load_calibration(path, expected_version="other")


def test_forward_start_reads_and_verifies_manifest(tmp_path) -> None:
    payload = {"schema_version": 1, "forward_start": "2026-11-14"}
    payload["manifest_sha256"] = payload_hash(payload)
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert _forward_start(path) == date(2026, 11, 14)

    payload["forward_start"] = "2026-11-15"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        _forward_start(path)


def test_latest_calibration_bounds_by_holdout_and_target() -> None:
    store = _Store([("cal-v1", "/tmp/cal.json")])
    row = _latest_calibration_version(
        store,  # type: ignore[arg-type]
        lead=1,
        target_date=date(2026, 11, 5),
        forward_start=date(2026, 11, 10),
    )
    assert row == ("cal-v1", "/tmp/cal.json")
    assert store.conn.params == (
        "probability_calibration",
        "equal_weight_residual_ensemble",
        1,
        date(2026, 11, 10),
        date(2026, 11, 5),
    )
    assert (
        _latest_calibration_version(
            _Store([]),  # type: ignore[arg-type]
            lead=1,
            target_date=date(2026, 11, 5),
            forward_start=date(2026, 11, 10),
        )
        is None
    )
