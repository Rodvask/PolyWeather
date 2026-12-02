from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from polyweather.domain.models import (
    Bracket,
    BracketKind,
    SettlementStatistic,
    Unit,
)
from polyweather.models.artifacts import (
    NOWCAST_FLOOR_MODEL_FAMILY,
    NOWCAST_MODEL_FAMILY,
    load_model_artifact,
    write_model_artifact,
)
from polyweather.models.baseline import ForecastSample, fit_residuals
from polyweather.models.challenger_artifacts import write_challenger_artifact
from scripts import predict_brackets

SOURCE_VERSION = "nowcast-15-2026-11-12-gfs_seamless-lead1"
STATION_ID = "polymarket_global:KLAX"
SUPPORTED = "70-71°F"
EMPTY = "72-73°F"
TARGET = "2026-11-13"
AS_OF = "2026-11-13T23:30:00Z"


@dataclass
class _Station:
    station_id: str = STATION_ID
    icao: str = "KLAX"
    timezone: str = "America/Los_Angeles"


@dataclass
class _Event:
    event_id: str = "event-1"
    slug: str = "event-slug"


@dataclass
class _Ref:
    date: date = date(2026, 11, 13)
    kind: SettlementStatistic = SettlementStatistic.HIGHEST


@dataclass
class _Spec:
    rule_hash: str = "rule-hash"


@dataclass
class _Market:
    market_id: str = "market-1"
    slug: str = "market-slug"
    condition_id: str | None = None
    outcome_prices: list[str] = field(default_factory=list)


@dataclass
class _MarketRow:
    bracket: Bracket
    market: _Market = field(default_factory=_Market)
    spec: _Spec = field(default_factory=_Spec)
    yes_token: str | None = None


class _Catalog:
    resolution_icao = None
    errors: list[str] = []
    station = _Station()
    event = _Event()
    ref = _Ref()

    def __init__(self) -> None:
        self.brackets = [
            Bracket(SUPPORTED, BracketKind.CLOSED, Decimal(70), Decimal(71), Unit.F),
            Bracket(EMPTY, BracketKind.CLOSED, Decimal(72), Decimal(73), Unit.F),
        ]
        self.markets = [_MarketRow(bracket=bracket) for bracket in self.brackets]


def _write_source(tmp_path: Path) -> Path:
    """Fit one nowcast group whose single support bracket leaves the other empty."""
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
        "model_family": NOWCAST_MODEL_FAMILY,
        "model_version": SOURCE_VERSION,
        "mode": "nowcast",
        "nowcast_model": "nowcast@15",
        "cutoff_hour": 15,
        "late_high_hour": 15,
        "lead_days": 1,
        "min_samples": 1,
        "data_cutoff": "2026-11-12",
        "n_samples": 10,
    }
    path = tmp_path / f"{SOURCE_VERSION}.json"
    write_model_artifact(
        path,
        model=model,
        model_version=SOURCE_VERSION,
        data_cutoff=date(2026, 11, 12),
        config=config,
        model_family=NOWCAST_MODEL_FAMILY,
    )
    return path


@dataclass
class _Captured:
    runs: list[tuple[object, list[object]]] = field(default_factory=list)
    features: list[dict[str, object]] = field(default_factory=list)
    configs: list[dict[str, object]] = field(default_factory=list)


def _install_inference_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    artifact_path: Path,
    extra_argv: list[str],
) -> _Captured:
    captured = _Captured()
    registered = load_model_artifact(
        artifact_path,
        allowed_families=(NOWCAST_MODEL_FAMILY, NOWCAST_FLOOR_MODEL_FAMILY),
    )
    shas = {registered.model_version: registered.sha256}

    class _Store:
        def __init__(self, _dsn: str) -> None:
            pass

        def __enter__(self) -> _Store:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def model_version_sha256(self, version: str) -> str | None:
            return shas.get(version)

        def latest_events(self, *, active: bool) -> list[object]:
            assert active
            return []

        def latest_book_quote(
            self,
            _token: str,
            *,
            as_of: object,
        ) -> None:
            assert as_of is not None
            return None

        def latest_price(
            self,
            _token: str,
            *,
            as_of: object,
        ) -> None:
            assert as_of is not None
            return None

        def record_prediction_run(
            self,
            run: object,
            rows: list[object],
        ) -> int:
            captured.runs.append((run, list(rows)))
            return 1

        def commit(self) -> None:
            return None

    real_payload_hash = predict_brackets.payload_hash

    def _spy_payload_hash(payload: dict[str, object]) -> str:
        if "station_id" not in payload:
            captured.configs.append(dict(payload))
        else:
            captured.features.append(dict(payload))
        return real_payload_hash(payload)

    monkeypatch.setattr(predict_brackets, "PostgresStore", _Store)
    monkeypatch.setattr(predict_brackets, "build_catalogs", lambda _events: [_Catalog()])
    monkeypatch.setattr(
        predict_brackets,
        "select_preferred_catalogs",
        lambda catalogs: list(catalogs),
    )
    monkeypatch.setattr(predict_brackets, "_forecast_c", lambda *_a, **_k: Decimal(20))
    monkeypatch.setattr(
        predict_brackets,
        "observed_so_far_f",
        lambda *_a, **_k: Decimal("70.5"),
    )
    monkeypatch.setattr(predict_brackets, "payload_hash", _spy_payload_hash)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "predict_brackets.py",
            "--target",
            TARGET,
            "--lead",
            "1",
            "--as-of",
            AS_OF,
            "--station",
            "KLAX",
            "--nowcast-artifact",
            str(artifact_path),
            "--persist",
            *extra_argv,
        ],
    )
    return captured


def _probabilities(rows: list[object]) -> dict[str, float]:
    return {
        row.bracket.label: row.probability  # type: ignore[attr-defined]
        for row in rows
    }


def test_default_nowcast_track_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    artifact_path = _write_source(tmp_path)
    captured = _install_inference_fakes(
        monkeypatch,
        artifact_path=artifact_path,
        extra_argv=[],
    )

    assert predict_brackets.main() == 0
    out = capsys.readouterr().out
    assert f"model_version={SOURCE_VERSION}" in out

    assert len(captured.runs) == 1
    run, rows = captured.runs[0]
    assert run.model_version == SOURCE_VERSION  # type: ignore[attr-defined]
    assert "ladder_floor" not in captured.configs[0]
    assert "ladder_floor" not in captured.features[0]
    assert _probabilities(rows) == {SUPPORTED: 1.0, EMPTY: 0.0}


def test_challenger_track_persists_floored_ladder_under_its_own_version(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    source_path = _write_source(tmp_path)
    source = load_model_artifact(
        source_path,
        allowed_families=(NOWCAST_MODEL_FAMILY,),
    )
    challenger_path = source_path.with_name(f"{source_path.stem}-floor1e-3.json")
    built = write_challenger_artifact(source, path=challenger_path, ladder_floor=1e-3)

    captured = _install_inference_fakes(
        monkeypatch,
        artifact_path=challenger_path,
        extra_argv=["--ladder-floor", "0.001"],
    )

    assert predict_brackets.main() == 0
    out = capsys.readouterr().out
    assert f"model_version={built.model_version}" in out
    assert "ladder_floor=0.001" in out

    run, rows = captured.runs[0]
    assert run.model_version == built.model_version  # type: ignore[attr-defined]
    assert run.model_version != SOURCE_VERSION  # type: ignore[attr-defined]
    probabilities = _probabilities(rows)
    assert probabilities[EMPTY] > 0.0
    assert probabilities[EMPTY] == pytest.approx(0.001 / 1.001)
    assert probabilities[SUPPORTED] == pytest.approx(1.0 / 1.001)
    assert sum(probabilities.values()) == pytest.approx(1.0)
    assert captured.configs[0]["ladder_floor"] == 0.001
    assert captured.configs[0]["model_family"] == NOWCAST_FLOOR_MODEL_FAMILY
    assert captured.features[0]["ladder_floor"] == 0.001


def test_ladder_floor_requires_a_challenger_artifact(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    artifact_path = _write_source(tmp_path)
    captured = _install_inference_fakes(
        monkeypatch,
        artifact_path=artifact_path,
        extra_argv=["--ladder-floor", "0.001"],
    )

    assert predict_brackets.main() == 1
    out = capsys.readouterr().out
    assert "--ladder-floor" in out
    assert "challenger" in out
    assert captured.runs == []


def test_challenger_artifact_requires_its_ladder_floor(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    source_path = _write_source(tmp_path)
    source = load_model_artifact(
        source_path,
        allowed_families=(NOWCAST_MODEL_FAMILY,),
    )
    challenger_path = source_path.with_name(f"{source_path.stem}-floor1e-3.json")
    write_challenger_artifact(source, path=challenger_path, ladder_floor=1e-3)
    captured = _install_inference_fakes(
        monkeypatch,
        artifact_path=challenger_path,
        extra_argv=[],
    )

    assert predict_brackets.main() == 1
    out = capsys.readouterr().out
    assert "--ladder-floor 0.001" in out
    assert captured.runs == []


def test_ladder_floor_mismatch_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    source_path = _write_source(tmp_path)
    source = load_model_artifact(
        source_path,
        allowed_families=(NOWCAST_MODEL_FAMILY,),
    )
    challenger_path = source_path.with_name(f"{source_path.stem}-floor1e-3.json")
    write_challenger_artifact(source, path=challenger_path, ladder_floor=1e-3)
    captured = _install_inference_fakes(
        monkeypatch,
        artifact_path=challenger_path,
        extra_argv=["--ladder-floor", "0.01"],
    )

    assert predict_brackets.main() == 1
    out = capsys.readouterr().out
    assert "does not match --ladder-floor" in out
    assert captured.runs == []


@pytest.mark.parametrize("value", ["0", "1.5", "-0.001"])
def test_ladder_floor_rejects_invalid_ranges(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["predict_brackets.py", "--target", TARGET, "--ladder-floor", value],
    )
    with pytest.raises(SystemExit) as exc:
        predict_brackets.main()
    assert exc.value.code == 2
