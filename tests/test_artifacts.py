from datetime import date, timedelta
from decimal import Decimal

import pytest

from polyweather.domain.models import SettlementStatistic
from polyweather.models.artifacts import (
    NOWCAST_MODEL_FAMILY,
    load_model_artifact,
    write_model_artifact,
)
from polyweather.models.baseline import ForecastSample, fit_residuals

SAMPLES = [
    ForecastSample(
        station_id="KLAX",
        date_local=date(2026, 1, 1) + timedelta(days=offset),
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        forecast_f=Decimal("70") + Decimal(offset),
        observed_f=Decimal("71") + Decimal(offset),
    )
    for offset in range(5)
]


def test_model_artifact_roundtrip(tmp_path) -> None:
    model = fit_residuals(SAMPLES, min_samples=1, seasonal=False)
    path = tmp_path / "nested" / "model.json"
    config = {"model": "gfs_seamless", "n_samples": len(SAMPLES)}
    sha256 = write_model_artifact(
        path,
        model=model,
        model_version="test-v1",
        data_cutoff=date(2026, 1, 5),
        config=config,
    )

    artifact = load_model_artifact(path)

    assert artifact.model.groups == model.groups
    assert artifact.model_version == "test-v1"
    assert artifact.data_cutoff == date(2026, 1, 5)
    assert artifact.config == config
    assert artifact.sha256 == sha256
    assert len(sha256) == 64


def test_model_artifact_rejects_unknown_schema(tmp_path) -> None:
    path = tmp_path / "model.json"
    path.write_text('{"artifact_schema": 999}', encoding="utf-8")

    with pytest.raises(ValueError, match="unsupported artifact schema"):
        load_model_artifact(path)


def test_nowcast_artifact_roundtrip_requires_explicit_family(tmp_path) -> None:
    model = fit_residuals(SAMPLES, min_samples=1, seasonal=False)
    path = tmp_path / "nowcast.json"
    config = {"mode": "nowcast", "cutoff_hour": 15}
    sha256 = write_model_artifact(
        path,
        model=model,
        model_version="nowcast-v1",
        data_cutoff=date(2026, 1, 5),
        config=config,
        model_family=NOWCAST_MODEL_FAMILY,
    )

    with pytest.raises(ValueError, match="unsupported model family"):
        load_model_artifact(path)

    artifact = load_model_artifact(path, allowed_families=(NOWCAST_MODEL_FAMILY,))
    assert artifact.model_family == NOWCAST_MODEL_FAMILY
    assert artifact.model_version == "nowcast-v1"
    assert artifact.config == config
    assert artifact.sha256 == sha256
