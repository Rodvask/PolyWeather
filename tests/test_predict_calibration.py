from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from polyweather.domain.models import (
    Bracket,
    BracketKind,
    SettlementStatistic,
    Unit,
)
from polyweather.models.calibrate import IsotonicCalibrator
from polyweather.models.calibration_artifacts import CalibrationArtifact
from polyweather.models.ensemble_artifacts import ENSEMBLE_MODEL_FAMILY
from scripts import predict_brackets


class _Store:
    def __init__(self, _dsn: str) -> None:
        self.shas = {
            "champion-v1": "ens-sha",
            "gfs-v1": "gfs-sha",
            "ecmwf-v1": "ecmwf-sha",
            "icon-v1": "icon-sha",
            "cal-v1": "cal-sha",
        }

    def __enter__(self) -> _Store:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def model_version_sha256(self, version: str) -> str | None:
        return self.shas.get(version)

    def latest_events(self, *, active: bool) -> list[object]:
        assert active
        return []

    def latest_book_quote(
        self,
        _token: str,
        *,
        as_of: object,
    ) -> tuple[Decimal, Decimal, object] | None:
        assert as_of is not None
        return None

    def latest_price(
        self,
        _token: str,
        *,
        as_of: object,
    ) -> tuple[object, Decimal] | None:
        assert as_of is not None
        return None


@dataclass
class _Model:
    groups: list[object] = field(default_factory=lambda: [object()])

    def bracket_probabilities_with_bounds(
        self, **kwargs: object
    ) -> dict[str, tuple[float, float, float]]:
        return {
            bracket.label: (0.5, 0.4, 0.6)
            for bracket in kwargs["brackets"]  # type: ignore[union-attr]
        }


@dataclass
class _ComponentArtifact:
    model: _Model
    model_version: str
    sha256: str
    config: dict[str, object]
    n_samples: int = 100


@dataclass
class _Component:
    model: str
    artifact: _ComponentArtifact


@dataclass
class _Ensemble:
    model_version: str = "champion-v1"
    sha256: str = "ens-sha"
    lead_days: int = 1
    data_cutoff: date = date(2026, 11, 10)
    n_samples: int = 100
    components: list[_Component] = field(default_factory=list)


@dataclass
class _Station:
    station_id: str = "polymarket_global:KLAX"
    icao: str = "KLAX"
    timezone: str = "America/Los_Angeles"


@dataclass
class _Event:
    event_id: str = "event-1"
    slug: str = "event-slug"


@dataclass
class _Ref:
    date: date = date(2026, 11, 11)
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
            Bracket("70-71°F", BracketKind.CLOSED, Decimal(70), Decimal(71), Unit.F),
            Bracket("72-73°F", BracketKind.CLOSED, Decimal(72), Decimal(73), Unit.F),
        ]
        self.markets = [_MarketRow(bracket=bracket) for bracket in self.brackets]


def _calibration(
    *,
    kinds: list[str] | None = None,
    bracket_source: str | None = None,
    shrinkage: float | None = None,
) -> CalibrationArtifact:
    calibrator = IsotonicCalibrator.fit([(0.2, False), (0.8, True)])
    assert calibrator is not None
    config: dict[str, object] = {
        "base_model_family": ENSEMBLE_MODEL_FAMILY,
        "base_models": ["gfs_seamless", "ecmwf_ifs025", "icon_seamless"],
        "lead_days": 1,
    }
    if kinds is not None:
        config["kinds"] = kinds
    if bracket_source is not None:
        config["bracket_source"] = bracket_source
    if shrinkage is not None:
        config["shrinkage"] = shrinkage
    return CalibrationArtifact(
        calibrator=calibrator,
        method="isotonic",
        model_version="cal-v1",
        model_family="probability_calibration",
        data_cutoff=date(2026, 11, 10),
        config=config,
        sha256="cal-sha",
    )


def _install_inference_fakes(
    monkeypatch: pytest.MonkeyPatch,
    calibration: CalibrationArtifact,
    catalog: _Catalog,
    *,
    market_blend_weight: float | None = None,
) -> None:
    model = _Model()
    components = [
        _Component(
            model=name,
            artifact=_ComponentArtifact(
                model=model,
                model_version=version,
                sha256=sha,
                config={"min_samples": 60},
            ),
        )
        for name, version, sha in (
            ("gfs_seamless", "gfs-v1", "gfs-sha"),
            ("ecmwf_ifs025", "ecmwf-v1", "ecmwf-sha"),
            ("icon_seamless", "icon-v1", "icon-sha"),
        )
    ]
    ensemble = _Ensemble(components=components)

    monkeypatch.setattr(predict_brackets, "PostgresStore", _Store)
    monkeypatch.setattr(
        predict_brackets,
        "_champion_for",
        lambda *_args, **_kwargs: (
            "champion-v1",
            ENSEMBLE_MODEL_FAMILY,
            Path("/tmp/champion.json"),
            {"lead_days": 1},
        ),
    )
    monkeypatch.setattr(predict_brackets, "load_ensemble_artifact", lambda _path: ensemble)
    monkeypatch.setattr(
        predict_brackets,
        "load_calibration_artifact",
        lambda _path: calibration,
    )
    monkeypatch.setattr(predict_brackets, "_forecast_c", lambda *_args, **_kwargs: Decimal(20))
    monkeypatch.setattr(predict_brackets, "build_catalogs", lambda _events: [catalog])
    monkeypatch.setattr(
        predict_brackets,
        "select_preferred_catalogs",
        lambda catalogs: list(catalogs),
    )
    argv = [
        "predict_brackets.py",
        "--target",
        "2026-11-11",
        "--lead",
        "1",
        "--as-of",
        "2026-11-11T12:00:00Z",
        "--station",
        "KLAX",
        "--champion",
        "--champion-family",
        ENSEMBLE_MODEL_FAMILY,
        "--calibration-artifact",
        "/tmp/cal.json",
    ]
    if market_blend_weight is not None:
        argv.extend(["--market-blend-weight", str(market_blend_weight)])
    monkeypatch.setattr("sys.argv", argv)


def test_champion_and_calibration_artifact_are_compatible(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_inference_fakes(monkeypatch, _calibration(), _Catalog())

    assert predict_brackets.main() == 0
    out = capsys.readouterr().out
    assert "model=ensemble+calibration" in out
    assert "model_version=cal-v1" in out
    assert "calibration_sha256=cal-sha" in out


def test_calibration_skips_uncovered_statistic(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = _Catalog()
    catalog.ref = _Ref(kind=SettlementStatistic.LOWEST)
    _install_inference_fakes(
        monkeypatch,
        _calibration(kinds=["highest"], bracket_source="market_catalog"),
        catalog,
    )

    assert predict_brackets.main() == 0
    out = capsys.readouterr().out
    assert "skip calibration kinds=['highest']" in out


def test_market_calibration_without_kinds_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_inference_fakes(
        monkeypatch,
        _calibration(bracket_source="market_catalog"),
        _Catalog(),
    )

    assert predict_brackets.main() == 1
    out = capsys.readouterr().out
    assert "market calibration artifact has no kinds" in out


def test_calibration_shrinkage_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_inference_fakes(monkeypatch, _calibration(shrinkage=0.5), _Catalog())

    assert predict_brackets.main() == 0
    out = capsys.readouterr().out
    assert "calibration_shrinkage=0.50" in out


def test_calibration_rejects_invalid_shrinkage(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_inference_fakes(monkeypatch, _calibration(shrinkage=1.5), _Catalog())

    assert predict_brackets.main() == 1
    out = capsys.readouterr().out
    assert "calibration artifact shrinkage must be in [0, 1]" in out


def test_market_blend_uses_complete_book_ladder(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = _Catalog()
    for index, market in enumerate(catalog.markets):
        market.yes_token = f"token-{index}"

    class _PricedStore(_Store):
        def latest_price(
            self,
            _token: str,
            *,
            as_of: object,
        ) -> tuple[object, Decimal] | None:
            return as_of, Decimal("0.5")

    _install_inference_fakes(
        monkeypatch,
        _calibration(),
        catalog,
        market_blend_weight=0.5,
    )
    monkeypatch.setattr(predict_brackets, "PostgresStore", _PricedStore)

    assert predict_brackets.main() == 0
    out = capsys.readouterr().out
    assert "market_blend=last_price weight=0.50" in out


def test_market_price_ladder_normalizes_complete_prices() -> None:
    catalog = _Catalog()
    for index, market in enumerate(catalog.markets):
        market.yes_token = f"token-{index}"

    class _StoreWithPrices(_Store):
        def latest_price(
            self,
            token: str,
            *,
            as_of: object,
        ) -> tuple[object, Decimal] | None:
            prices = {
                "token-0": Decimal("0.7"),
                "token-1": Decimal("0.3"),
            }
            price = prices.get(token)
            return None if price is None else (as_of, price)

    as_of = datetime(2026, 11, 11, 12, tzinfo=UTC)
    ladder, reason = predict_brackets._market_price_ladder(
        _StoreWithPrices(""),
        catalog,
        as_of=as_of,
        max_age_seconds=900,
    )
    assert reason == "last_price"
    assert ladder is not None
    assert sum(ladder.values()) == pytest.approx(1.0)
    assert ladder["70-71°F"] == pytest.approx(0.7)
    assert ladder["72-73°F"] == pytest.approx(0.3)


@pytest.mark.parametrize(
    "arguments",
    [
        ["--market-blend-weight", "1.5"],
        ["--market-blend-weight", "-0.1"],
        ["--market-price-max-age-seconds", "0"],
    ],
)
def test_market_blend_rejects_invalid_ranges(
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["predict_brackets.py", "--target", "2026-11-11", *arguments],
    )
    with pytest.raises(SystemExit) as exc:
        predict_brackets.main()
    assert exc.value.code == 2


def test_market_blend_run_config_records_counts() -> None:
    config = predict_brackets._market_blend_run_config(
        weight=0.5,
        max_age_seconds=900,
        applied_ladders=2,
        skip_reasons={"stale_price": 1, "missing_price": 3},
    )
    assert config == {
        "weight": 0.5,
        "source": "last_price",
        "max_age_seconds": 900,
        "applied_ladders": 2,
        "skipped_ladders": 4,
        "skip_reasons": {
            "missing_price": 3,
            "stale_price": 1,
        },
    }

    all_skipped = predict_brackets._market_blend_run_config(
        weight=0.5,
        max_age_seconds=900,
        applied_ladders=0,
        skip_reasons={"stale_price": 2},
    )
    assert all_skipped["applied_ladders"] == 0
    assert all_skipped["skipped_ladders"] == 2
    assert all_skipped["skip_reasons"] == {"stale_price": 2}
    assert all_skipped["weight"] == 0.5
    assert all_skipped["max_age_seconds"] == 900
