from datetime import date, timedelta

import pytest

from polyweather.models.drift import ResidualPoint, detect_residual_drift


def _series(end: date, *, days: int, error: float) -> list[ResidualPoint]:
    return [ResidualPoint(end - timedelta(days=offset), error) for offset in range(days)]


def test_drift_stable_residuals_keep_full_risk() -> None:
    end = date(2026, 11, 9)
    points = [
        ResidualPoint(end - timedelta(days=offset), 2.0 if offset % 2 else -2.0)
        for offset in range(42)
    ]
    result = detect_residual_drift(points, end_date=end)
    assert result.status == "ok"
    assert result.risk_multiplier == 1.0
    assert result.recent.n == 14
    assert result.reference.n == 28
    assert result.mae_ratio == pytest.approx(1.0)


def test_drift_warning_halves_risk_and_severe_pauses() -> None:
    end = date(2026, 11, 9)
    # Reference MAE 3, recent MAE 4 -> ratio 1.33 and delta 1.0: warning.
    points = _series(end, days=14, error=4.0) + [
        ResidualPoint(end - timedelta(days=14 + offset), 3.0) for offset in range(28)
    ]
    warning = detect_residual_drift(points, end_date=end)
    assert warning.status == "warning"
    assert warning.risk_multiplier == 0.5

    severe = detect_residual_drift(
        _series(end, days=14, error=5.0)
        + [ResidualPoint(end - timedelta(days=14 + offset), 1.0) for offset in range(28)],
        end_date=end,
    )
    assert severe.status == "drift"
    assert severe.risk_multiplier == 0.0


def test_drift_insufficient_evidence_fails_closed() -> None:
    end = date(2026, 11, 9)
    result = detect_residual_drift(
        [ResidualPoint(end, 10.0)],
        end_date=end,
        min_samples=5,
    )
    assert result.status == "insufficient"
    assert result.risk_multiplier == 0.0
    assert "insufficient_samples" in result.reason


def test_drift_insufficient_multiplier_is_configurable() -> None:
    end = date(2026, 11, 9)
    result = detect_residual_drift(
        [ResidualPoint(end, 10.0)],
        end_date=end,
        min_samples=5,
        insufficient_multiplier=0.25,
    )
    assert result.status == "insufficient"
    assert result.risk_multiplier == 0.25


def test_drift_duplicate_dates_use_last_observation() -> None:
    end = date(2026, 11, 9)
    points = [ResidualPoint(end - timedelta(days=offset), 1.0) for offset in range(42)]
    points.append(ResidualPoint(end, 20.0))
    result = detect_residual_drift(points, end_date=end)
    # The duplicate day is counted once, so the window still has 14 days.
    assert result.recent.n == 14
    assert result.status in {"warning", "drift"}


def test_drift_bias_toward_zero_is_not_a_risk_signal() -> None:
    end = date(2026, 11, 9)
    points = _series(end, days=14, error=1.0) + [
        ResidualPoint(end - timedelta(days=14 + offset), 5.0) for offset in range(28)
    ]
    result = detect_residual_drift(points, end_date=end)
    assert result.bias_shift_f == pytest.approx(4.0)
    assert result.bias_worsening_f == 0.0
    assert result.status == "ok"
    assert result.risk_multiplier == 1.0


def test_drift_report_converts_forecast_celsius_to_fahrenheit() -> None:
    from decimal import Decimal

    from polyweather.models.drift_data import to_f

    assert to_f(Decimal("20"), "°C") == pytest.approx(68.0)
    assert to_f(Decimal("68"), "F") == pytest.approx(68.0)
    assert to_f(Decimal("68"), "kelvin") is None


def _scope(
    *,
    model: str = "gfs_seamless",
    multiplier: float = 1.0,
    status: str = "ok",
    station: str = "NYC",
    lead: int = 1,
    statistic: str = "highest",
) -> dict[str, object]:
    return {
        "station_id": station,
        "model": model,
        "lead_days": lead,
        "statistic": statistic,
        "risk_multiplier": multiplier,
        "status": status,
    }


def test_drift_index_uses_exact_model_and_lead() -> None:
    from polyweather.models.drift import DriftMultiplierIndex

    index = DriftMultiplierIndex(
        [
            _scope(model="gfs_seamless", multiplier=0.5, status="warning"),
            _scope(model="gfs_seamless", multiplier=1.0, lead=2),
        ]
    )
    assert index.multiplier(
        station_id="NYC",
        model="gfs_seamless",
        statistic="highest",
        lead_days=1,
    ) == (0.5, "drift_warning")
    assert index.multiplier(
        station_id="NYC",
        model="gfs_seamless",
        statistic="highest",
        lead_days=2,
    ) == (1.0, "drift_ok")


def test_drift_index_strips_calibration_suffix() -> None:
    from polyweather.models.drift import DriftMultiplierIndex

    index = DriftMultiplierIndex(
        [
            _scope(model="gfs_seamless", multiplier=0.5, status="warning"),
            _scope(model="ecmwf_ifs025", multiplier=1.0),
            _scope(model="icon_seamless", multiplier=1.0),
        ]
    )
    assert index.multiplier(
        station_id="NYC",
        model="gfs_seamless+calibration",
        statistic="highest",
        lead_days=1,
    ) == (0.5, "drift_warning")
    assert index.multiplier(
        station_id="NYC",
        model="ensemble+calibration",
        statistic="highest",
        lead_days=1,
    ) == (0.5, "drift_warning")


def test_drift_index_ensemble_takes_worst_member() -> None:
    from polyweather.models.drift import DriftMultiplierIndex

    index = DriftMultiplierIndex(
        [
            _scope(model="gfs_seamless", multiplier=1.0),
            _scope(model="ecmwf_ifs025", multiplier=0.5, status="warning"),
            _scope(model="icon_seamless", multiplier=0.0, status="drift"),
        ]
    )
    assert index.multiplier(
        station_id="NYC",
        model="ensemble",
        statistic="highest",
        lead_days=1,
    ) == (0.0, "drift_drift")


def test_drift_index_missing_scope_fails_closed() -> None:
    from polyweather.models.drift import DriftMultiplierIndex

    index = DriftMultiplierIndex([_scope(model="gfs_seamless")])
    assert index.multiplier(
        station_id="NYC",
        model="gfs_seamless",
        statistic="lowest",
        lead_days=1,
    ) == (0.0, "drift_scope_missing")
    assert index.multiplier(
        station_id="NYC",
        model="ensemble",
        statistic="highest",
        lead_days=7,
    ) == (0.0, "drift_scope_missing")


def test_drift_index_rejects_duplicate_or_invalid_scopes() -> None:
    from polyweather.models.drift import DriftMultiplierIndex

    with pytest.raises(ValueError, match="duplicate drift scope"):
        DriftMultiplierIndex([_scope(), _scope()])
    with pytest.raises(ValueError, match="out of range"):
        DriftMultiplierIndex([_scope(multiplier=1.5)])


def test_drift_index_ensemble_requires_all_reported_members() -> None:
    from polyweather.models.drift import DriftMultiplierIndex

    index = DriftMultiplierIndex(
        [
            _scope(model="gfs_seamless", lead=1),
            _scope(model="ecmwf_ifs025", lead=1),
            _scope(model="icon_seamless", lead=2),
        ]
    )
    assert index.multiplier(
        station_id="NYC",
        model="ensemble",
        statistic="highest",
        lead_days=1,
    ) == (0.0, "drift_scope_missing")


def test_drift_index_ensemble_rejects_filtered_report() -> None:
    from polyweather.models.drift import DriftMultiplierIndex

    index = DriftMultiplierIndex([_scope(model="gfs_seamless")])
    assert index.multiplier(
        station_id="NYC",
        model="ensemble",
        statistic="highest",
        lead_days=1,
    ) == (0.0, "drift_scope_missing")


def test_report_hash_ignores_generation_time_but_not_content() -> None:
    from scripts.drift_report import _report_hash

    payload = {
        "generated_at": "2026-11-10T15:00:00+00:00",
        "start": "2026-09-01",
        "end": "2026-11-09",
        "complete": True,
        "scopes": [],
    }
    rerun = {**payload, "generated_at": "2026-11-10T16:00:00+00:00"}
    changed = {**payload, "end": "2026-11-10"}
    assert _report_hash(payload) == _report_hash(rerun)
    assert _report_hash(payload) != _report_hash(changed)


def test_nowcast_loader_rebuilds_anchor_and_skips_missing_observations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from decimal import Decimal

    from polyweather.domain.models import SettlementStatistic
    from polyweather.domain.stations import initial_stations
    from polyweather.models import drift_data
    from polyweather.models.baseline import ForecastSample

    station = initial_stations()[0]
    sample = ForecastSample(
        station_id=station.station_id,
        date_local=date(2026, 11, 9),
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        forecast_f=Decimal("58"),
        observed_f=Decimal("60"),
    )

    class Store:
        def training_samples(self, **kwargs: object) -> tuple[ForecastSample, ...]:
            assert kwargs["model"] == "gfs_seamless"
            return (sample,)

    monkeypatch.setattr(
        drift_data,
        "observed_so_far_f",
        lambda *args, **kwargs: Decimal("62"),
    )
    grouped, skipped = drift_data.load_nowcast_residual_points(
        Store(),  # type: ignore[arg-type]
        start=date(2026, 11, 1),
        end=date(2026, 11, 9),
        stations=[],
        base_model="gfs_seamless",
        base_lead_days=1,
        cutoff_hour=15,
        late_high_hour=15,
    )
    key = (station.station_id, "nowcast@15", 1, "highest")
    assert grouped[key][0].error_f == pytest.approx(2.0)
    assert skipped == 0

    monkeypatch.setattr(
        drift_data,
        "observed_so_far_f",
        lambda *args, **kwargs: None,
    )
    grouped, skipped = drift_data.load_nowcast_residual_points(
        Store(),  # type: ignore[arg-type]
        start=date(2026, 11, 1),
        end=date(2026, 11, 9),
        stations=[],
        base_model="gfs_seamless",
        base_lead_days=1,
        cutoff_hour=15,
        late_high_hour=15,
    )
    assert grouped == {}
    assert skipped == 1


def test_nowcast_config_reads_registry_without_artifact_file() -> None:
    from datetime import date

    from scripts.drift_report import _load_nowcast_config

    class Result:
        def fetchone(self) -> tuple[object, ...]:
            return (
                "nowcast-test",
                "a" * 64,
                {
                    "model": "gfs_seamless",
                    "lead_days": 1,
                    "cutoff_hour": 15,
                    "late_high_hour": 15,
                    "nowcast_model": "nowcast@15",
                },
                date(2026, 11, 9),
            )

    class Connection:
        def execute(self, *args: object, **kwargs: object) -> Result:
            return Result()

    class Store:
        conn = Connection()

        def model_version_sha256(self, version: str) -> str:
            assert version == "nowcast-test"
            return "a" * 64

    config = _load_nowcast_config(Store(), None, disabled=False)  # type: ignore[arg-type]
    assert config is not None
    assert config["source"] == "registry"
    assert config["nowcast_model"] == "nowcast@15"
    assert config["base_lead_days"] == 1


def test_drift_index_ensemble_ignores_non_member_scopes() -> None:
    from polyweather.models.drift import DriftMultiplierIndex

    index = DriftMultiplierIndex(
        [
            _scope(model="nowcast@15", lead=1),
            _scope(model="gfs_seamless", lead=1),
            _scope(model="ecmwf_ifs025", lead=1),
            _scope(model="icon_seamless", lead=1),
        ]
    )
    assert index.multiplier(
        station_id="NYC",
        model="ensemble",
        statistic="highest",
        lead_days=1,
    ) == (1.0, "drift_ok")
