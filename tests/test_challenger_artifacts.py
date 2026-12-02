from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from polyweather.domain.models import SettlementStatistic
from polyweather.models.artifacts import (
    MODEL_FAMILY,
    NOWCAST_FLOOR_MODEL_FAMILY,
    NOWCAST_MODEL_FAMILY,
    load_model_artifact,
    write_model_artifact,
)
from polyweather.models.baseline import ForecastSample, fit_residuals
from polyweather.models.challenger_artifacts import (
    DEFAULT_LADDER_FLOOR,
    ChallengerArtifact,
    challenger_model_version,
    floor_suffix,
    write_challenger_artifact,
)
from scripts.forward_epoch import build_manifest

ROOT = Path(__file__).resolve().parents[1]
LOCK_PATH = ROOT / "docs" / "forward-lock-2026-11-14.json"
SOURCE_VERSION = "nowcast-15-2026-11-12-gfs_seamless-lead1"
STATION_ID = "polymarket_global:KLAX"


def _write_source(
    tmp_path: Path,
    *,
    model_family: str = NOWCAST_MODEL_FAMILY,
    model_version: str = SOURCE_VERSION,
) -> Path:
    """Write a fitted nowcast artifact whose ladder has zero-support branches."""
    samples = [
        ForecastSample(
            station_id=STATION_ID,
            date_local=date(2026, 11, day),
            statistic=SettlementStatistic.HIGHEST,
            model="nowcast@15",
            lead_days=15,
            forecast_f=Decimal(68),
            observed_f=Decimal(68),
        )
        for day in range(1, 11)
    ]
    model = fit_residuals(samples, min_samples=1)
    config = {
        "base_model": "gfs_seamless",
        "model": "gfs_seamless",
        "model_family": model_family,
        "model_version": model_version,
        "mode": "nowcast",
        "nowcast_model": "nowcast@15",
        "cutoff_hour": 15,
        "late_high_hour": 15,
        "lead_days": 1,
        "min_samples": 1,
        "data_cutoff": "2026-11-12",
        "n_samples": 10,
    }
    path = tmp_path / f"{model_version}.json"
    write_model_artifact(
        path,
        model=model,
        model_version=model_version,
        data_cutoff=date(2026, 11, 12),
        config=config,
        model_family=model_family,
    )
    return path


def test_floor_suffix_encodes_the_epsilon_exactly() -> None:
    assert floor_suffix(1e-3) == "floor1e-3"
    assert floor_suffix(DEFAULT_LADDER_FLOOR) == "floor1e-3"
    assert floor_suffix(0.005) == "floor5e-3"
    assert floor_suffix(0.25) == "floor2.5e-1"


@pytest.mark.parametrize("ladder_floor", [0.0, -1e-3, 1.0, 1.5])
def test_floor_suffix_rejects_a_floor_outside_the_open_unit_interval(
    ladder_floor: float,
) -> None:
    with pytest.raises(ValueError, match="ladder_floor must be in"):
        floor_suffix(ladder_floor)


def test_challenger_model_version_appends_the_floor_suffix() -> None:
    version = challenger_model_version(SOURCE_VERSION, 1e-3)
    assert version == f"{SOURCE_VERSION}-floor1e-3"
    assert version != SOURCE_VERSION
    with pytest.raises(ValueError):
        challenger_model_version(SOURCE_VERSION, 0.0)


def test_challenger_artifact_is_its_own_version_and_family(tmp_path: Path) -> None:
    source_path = _write_source(tmp_path)
    source = load_model_artifact(source_path, allowed_families=(NOWCAST_MODEL_FAMILY,))
    source_bytes = source_path.read_bytes()

    built = write_challenger_artifact(
        source,
        path=tmp_path / "challenger.json",
        ladder_floor=1e-3,
    )

    assert isinstance(built, ChallengerArtifact)
    assert built.model_version == f"{SOURCE_VERSION}-floor1e-3"
    assert built.model_family == NOWCAST_FLOOR_MODEL_FAMILY
    assert built.model_family != source.model_family
    assert built.ladder_floor == 1e-3
    assert built.data_cutoff == source.data_cutoff == date(2026, 11, 12)
    assert built.config["ladder_floor"] == 1e-3
    assert built.config["base_model_version"] == SOURCE_VERSION
    assert built.config["model_version"] == built.model_version
    assert built.config["model_family"] == NOWCAST_FLOOR_MODEL_FAMILY
    # The point-in-time inputs are inherited unchanged: only the ladder moves.
    assert built.config["cutoff_hour"] == source.config["cutoff_hour"]
    assert built.config["lead_days"] == source.config["lead_days"]
    assert built.config["n_samples"] == source.config["n_samples"]
    assert built.model.groups == source.model.groups

    loaded = load_model_artifact(
        tmp_path / "challenger.json",
        allowed_families=(NOWCAST_FLOOR_MODEL_FAMILY,),
    )
    assert loaded.model_version == built.model_version
    assert loaded.sha256 == built.sha256
    assert loaded.sha256 != source.sha256
    assert loaded.model.groups == source.model.groups

    assert source_path.read_bytes() == source_bytes


def test_challenger_artifact_does_not_touch_a_locked_source(tmp_path: Path) -> None:
    source_path = _write_source(tmp_path)
    lock = json.loads(LOCK_PATH.read_text())
    locked_versions = {str(model["model_version"]) for model in lock["models"]}

    source = load_model_artifact(source_path, allowed_families=(NOWCAST_MODEL_FAMILY,))
    built = write_challenger_artifact(source, path=tmp_path / "challenger.json")

    assert built.model_version not in locked_versions
    assert challenger_model_version(SOURCE_VERSION, 1e-3) not in locked_versions
    assert source.model_version not in {built.model_version}


def test_challenger_artifact_rejects_a_non_nowcast_source(tmp_path: Path) -> None:
    source_path = _write_source(tmp_path, model_family=MODEL_FAMILY)
    source = load_model_artifact(source_path, allowed_families=(MODEL_FAMILY,))

    with pytest.raises(ValueError, match="nowcast artifact"):
        write_challenger_artifact(source, path=tmp_path / "challenger.json")


@pytest.mark.parametrize("ladder_floor", [0.0, 1.0])
def test_challenger_artifact_rejects_an_invalid_floor(
    tmp_path: Path,
    ladder_floor: float,
) -> None:
    source_path = _write_source(tmp_path)
    source = load_model_artifact(source_path, allowed_families=(NOWCAST_MODEL_FAMILY,))

    with pytest.raises(ValueError, match="ladder_floor must be in"):
        write_challenger_artifact(
            source,
            path=tmp_path / "challenger.json",
            ladder_floor=ladder_floor,
        )


def test_locked_manifest_registry_check_still_passes() -> None:
    """The locked versions keep their manifest and evaluation contract."""
    payload = json.loads(LOCK_PATH.read_text())
    declared = payload.pop("manifest_sha256")

    rebuilt = build_manifest(
        [dict(model) for model in payload["models"]],
        forward_start=date.fromisoformat(str(payload["forward_start"])),
        primary=str(payload["primary_model_version"]),
        locked_at=datetime.fromisoformat(str(payload["locked_at"])),
        cutoff_hour=int(payload["decision_cutoff_hour"]),
        grace_minutes=int(payload["cutoff_grace_minutes"]),
    )

    assert rebuilt["manifest_sha256"] == declared
    assert [
        (str(model["model_version"]), str(model["role"])) for model in rebuilt["models"]
    ] == [
        (str(model["model_version"]), str(model["role"]))
        for model in payload["models"]
    ]
    locked_versions = {str(model["model_version"]) for model in payload["models"]}
    assert challenger_model_version(
        str(payload["primary_model_version"]),
        1e-3,
    ) not in locked_versions
