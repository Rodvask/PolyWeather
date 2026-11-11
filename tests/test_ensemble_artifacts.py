from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from polyweather.domain.models import SettlementStatistic
from polyweather.models.artifacts import load_model_artifact, write_model_artifact
from polyweather.models.baseline import EmpiricalResidualModel, ResidualGroup, ResidualKey
from polyweather.models.ensemble import combine_probability_estimates
from polyweather.models.ensemble_artifacts import (
    ComponentArtifact,
    load_ensemble_artifact,
    write_ensemble_artifact,
)


def _component(tmp_path, model: str, cutoff: date = date(2026, 11, 9)):
    path = tmp_path / f"{model}.json"
    residual_model = EmpiricalResidualModel(
        groups={
            ResidualKey(
                station_id="polyweather_global:KLAX",
                statistic=SettlementStatistic.HIGHEST,
                model=model,
                lead_days=1,
                month=None,
            ): ResidualGroup(residuals=(Decimal("0"),), bias=Decimal("0")),
        },
    )
    config = {
        "model": model,
        "lead_days": 1,
        "min_samples": 1,
        "n_samples": 1,
    }
    write_model_artifact(
        path,
        model=residual_model,
        model_version=f"{model}-2026-11-09",
        data_cutoff=cutoff,
        config=config,
    )
    return ComponentArtifact(model=model, path=path, artifact=load_model_artifact(path))


def test_ensemble_bundle_roundtrip(tmp_path) -> None:
    components = (
        _component(tmp_path, "gfs_seamless"),
        _component(tmp_path, "ecmwf_ifs025"),
    )
    config = {
        "model": "ensemble",
        "lead_days": 1,
        "min_samples": 1,
        "n_samples": 2,
    }
    path = tmp_path / "ensemble.json"
    sha256 = write_ensemble_artifact(
        path,
        model_version="ensemble-2026-11-09",
        components=components,
        config=config,
    )

    bundle = load_ensemble_artifact(path)

    assert bundle.sha256 == sha256
    assert bundle.model_version == "ensemble-2026-11-09"
    assert bundle.data_cutoff == date(2026, 11, 9)
    assert bundle.lead_days == 1
    assert bundle.config["data_cutoff"] == "2026-11-09"
    assert bundle.config["lead_days"] == 1
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert all(item["data_cutoff"] == "2026-11-09" for item in payload["components"])
    assert all(item["lead_days"] == 1 for item in payload["components"])
    assert all(
        component.artifact.data_cutoff == bundle.data_cutoff for component in bundle.components
    )
    assert all(
        int(component.artifact.config["lead_days"]) == bundle.lead_days
        for component in bundle.components
    )
    assert [component.model for component in bundle.components] == [
        "ecmwf_ifs025",
        "gfs_seamless",
    ]


def test_ensemble_rejects_mixed_cutoffs(tmp_path) -> None:
    components = (
        _component(tmp_path, "gfs_seamless"),
        _component(tmp_path, "ecmwf_ifs025", date(2026, 11, 8)),
    )

    with pytest.raises(ValueError, match="data_cutoff"):
        write_ensemble_artifact(
            tmp_path / "ensemble.json",
            model_version="ensemble-mixed",
            components=components,
            config={"lead_days": 1},
        )


def test_ensemble_rejects_config_cutoff_mismatch(tmp_path) -> None:
    components = (
        _component(tmp_path, "gfs_seamless"),
        _component(tmp_path, "ecmwf_ifs025"),
    )

    with pytest.raises(ValueError, match="config data_cutoff"):
        write_ensemble_artifact(
            tmp_path / "ensemble.json",
            model_version="ensemble-mismatch",
            components=components,
            config={"lead_days": 1, "data_cutoff": "2026-11-08"},
        )


def test_ensemble_detects_component_tampering(tmp_path) -> None:
    components = (
        _component(tmp_path, "gfs_seamless"),
        _component(tmp_path, "ecmwf_ifs025"),
    )
    path = tmp_path / "ensemble.json"
    write_ensemble_artifact(
        path,
        model_version="ensemble-2026-11-09",
        components=components,
        config={"lead_days": 1},
    )
    tampered = json.loads(components[0].path.read_text(encoding="utf-8"))
    tampered["groups"][0]["bias"] = "1"
    components[0].path.write_text(json.dumps(tampered), encoding="utf-8")

    with pytest.raises(ValueError, match="sha256"):
        load_ensemble_artifact(path)


def test_combine_probability_estimates_uses_min_lcb() -> None:
    combined = combine_probability_estimates(
        (
            {"a": (0.6, 0.5), "b": (0.4, 0.3)},
            {"a": (0.8, 0.7), "b": (0.2, 0.1)},
        ),
    )

    assert combined["a"][0] == pytest.approx(0.7)
    assert combined["a"][1] == pytest.approx(0.5)
    assert combined["b"][0] == pytest.approx(0.3)
    assert combined["b"][1] == pytest.approx(0.1)


def test_combine_probability_estimates_rejects_partial_ladders() -> None:
    with pytest.raises(ValueError, match="identical labels"):
        combine_probability_estimates(
            (
                {"a": (0.6, 0.5), "b": (0.4, 0.3)},
                {"a": (1.0, 0.9)},
            ),
        )
