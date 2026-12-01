from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date
from decimal import Decimal

import pytest

from polyweather.domain.models import SettlementStatistic, Venue
from polyweather.domain.stations import require_station
from polyweather.models.baseline import ForecastSample
from polyweather.models.economics import Trade, WalkForwardSummary
from scripts.benchmark_closed import (
    EconomicRow,
    _build_nowcast_samples,
    _cluster_bootstrap_delta,
    _economic_report,
    _logit_blend,
    _market_entropy,
    _print_nowcast_group,
    _print_temperature_groups,
    _print_walk_forward_blend,
    _print_walk_forward_group,
    _proper_metrics_report,
    _temperature_rows,
    _walk_forward_report,
    _write_report,
    main,
)


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--walk-forward-max-daily-loss", "0"),
        ("--walk-forward-max-drawdown", "1.1"),
    ],
)
def test_benchmark_cli_rejects_invalid_walk_forward_limits(
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    value: str,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed",
            "--economic",
            "--economic-walk-forward",
            flag,
            value,
        ],
    )
    with pytest.raises(SystemExit):
        main()


def test_benchmark_cli_requires_walk_forward_for_stress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["benchmark_closed", "--economic", "--economic-stress"],
    )
    with pytest.raises(SystemExit):
        main()


def test_benchmark_cli_fill_engine_is_an_alias_for_nautilus(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["benchmark_closed", "--start", "2026-11-10", "--end", "2026-11-11", "--fill-engine"],
    )

    with pytest.raises(SystemExit) as exit_info:
        main()

    assert exit_info.value.code == 2
    assert "--nautilus requires --economic" in capsys.readouterr().err


def test_nowcast_samples_use_cached_anchor_without_observation_lookup() -> None:
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    target = date(2026, 11, 10)
    key = (station.station_id, target, SettlementStatistic.HIGHEST)
    sample = ForecastSample(
        station_id=station.station_id,
        date_local=target,
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        forecast_f=Decimal("68"),
        observed_f=Decimal("67"),
    )
    result = _build_nowcast_samples(
        object(),  # type: ignore[arg-type]
        [sample],
        cutoff_hour=15,
        late_high_hour=15,
        stations={station.station_id: station},
        anchors={key: Decimal("75")},
    )
    assert result[key].forecast_f == Decimal("75")
    assert result[key].observed_f == Decimal("67")


def test_logit_blend_endpoints_recover_inputs() -> None:
    model = {"a": 0.2, "b": 0.3, "c": 0.5}
    market = {"a": 0.5, "b": 0.25, "c": 0.25}
    assert _logit_blend(model, market, market_weight=0.0) == pytest.approx(model)
    assert _logit_blend(model, market, market_weight=1.0) == pytest.approx(market)


def test_logit_blend_normalizes_and_requires_matching_labels() -> None:
    blended = _logit_blend(
        {"a": 0.2, "b": 0.8},
        {"a": 0.6, "b": 0.4},
        market_weight=0.5,
    )
    assert blended is not None
    assert sum(blended.values()) == pytest.approx(1.0)
    assert blended["a"] > 0.2
    assert blended["b"] < 0.8
    assert _logit_blend({"a": 1.0}, {"b": 1.0}, market_weight=0.5) is None


def test_walk_forward_blend_selects_from_prior_dates_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    prior_model = {"a": 0.9, "b": 0.1}
    prior_market = {"a": 0.1, "b": 0.9}
    target_model = {"a": 0.1, "b": 0.9}
    target_market = {"a": 0.9, "b": 0.1}
    signals = [
        (date(2026, 10, 1), "KLAX", prior_model, prior_market, "a", ("a", "b")),
        (date(2026, 10, 2), "KLAX", prior_model, prior_market, "a", ("a", "b")),
        (date(2026, 10, 3), "KLAX", target_model, target_market, "a", ("a", "b")),
    ]

    _print_walk_forward_blend(
        signals, (0.0, 1.0), min_history=2, objective="brier",
    )

    output = capsys.readouterr().out
    assert "selected_weights" in output
    assert "0.00:1" in output
    assert "1.00:0" not in output
    assert "nowcast 1 " in output
    assert "market 1 " in output


def test_walk_forward_blend_groups_by_station(
    capsys: pytest.CaptureFixture[str],
) -> None:
    model = {"a": 0.6, "b": 0.4}
    market = {"a": 0.4, "b": 0.6}
    signals = [
        (date(2026, 10, day), "KLAX", model, market, "a", ("a", "b"))
        for day in (1, 2, 3)
    ]

    _print_walk_forward_blend(
        signals,
        (0.0, 1.0),
        min_history=2,
        objective="brier",
        group_by="station",
    )

    output = capsys.readouterr().out
    assert "by station" in output
    assert "KLAX blend 1 " in output


def test_market_entropy_is_zero_for_a_certain_ladder() -> None:
    assert _market_entropy({"a": 1.0, "b": 0.0}) == 0.0
    assert _market_entropy({"a": 0.5, "b": 0.5}) == pytest.approx(0.693147, abs=1e-6)


def test_walk_forward_blend_groups_by_market_entropy_regime(
    capsys: pytest.CaptureFixture[str],
) -> None:
    labels = ("a", "b")
    rows = [
        (
            date(2026, 10, day),
            "KLAX",
            0.5,
            ({"a": 0.5, "b": 0.5}, "a", labels),
            ({"a": 0.5, "b": 0.5}, "a", labels),
            (market, "a", labels),
        )
        for day, market in (
            (1, {"a": 1.0, "b": 0.0}),
            (2, {"a": 0.99, "b": 0.01}),
            (3, {"a": 0.9, "b": 0.1}),
            (4, {"a": 0.75, "b": 0.25}),
            (5, {"a": 0.5, "b": 0.5}),
        )
    ]

    _print_walk_forward_group("regime", rows, selected_text="0.50:5")

    output = capsys.readouterr().out
    assert "by regime" in output
    assert "regime_split=exploratory_post_hoc" in output
    assert "regime_entropy_terciles q1=" in output
    assert "brier_delta_vs_market ci95=" in output
    assert "low blend 2 " in output
    assert "mid blend 2 " in output
    assert "high blend 1 " in output


def test_nowcast_group_reports_regime_and_bootstrap(
    capsys: pytest.CaptureFixture[str],
) -> None:
    labels = ("a", "b")
    signals = [
        (
            date(2026, 10, day),
            "KLAX",
            {"a": 0.5, "b": 0.5},
            market,
            "a",
            labels,
        )
        for day, market in (
            (1, {"a": 1.0, "b": 0.0}),
            (2, {"a": 0.99, "b": 0.01}),
            (3, {"a": 0.9, "b": 0.1}),
            (4, {"a": 0.75, "b": 0.25}),
            (5, {"a": 0.5, "b": 0.5}),
        )
    ]

    _print_nowcast_group("regime", signals)

    output = capsys.readouterr().out
    assert "NOWCAST by regime" in output
    assert "regime_split=exploratory_post_hoc" in output
    assert "brier_delta_nowcast_vs_market ci95=" in output
    assert "low nowcast 2 " in output
    assert "mid nowcast 2 " in output
    assert "high nowcast 1 " in output


def test_cluster_bootstrap_delta_resamples_dates() -> None:
    labels = ("a", "b")
    blend = ({"a": 0.9, "b": 0.1}, "a", labels)
    market = ({"a": 0.5, "b": 0.5}, "a", labels)
    rows = [
        (
            date(2026, 10, day),
            "KLAX",
            0.5,
            blend,
            blend,
            market,
        )
        for day in (1, 2)
    ]
    low, high = _cluster_bootstrap_delta(
        rows,
        policy_index=3,
        reference_index=5,
        metric="brier",
        resamples=100,
    )
    assert low == pytest.approx(-0.48)
    assert high == pytest.approx(-0.48)


def test_walk_forward_blend_requires_min_history(
    capsys: pytest.CaptureFixture[str],
) -> None:
    model = {"a": 0.5, "b": 0.5}
    signals = [
        (date(2026, 10, 1), "KLAX", model, model, "a", ("a", "b")),
        (date(2026, 10, 2), "KLAX", model, model, "a", ("a", "b")),
    ]

    _print_walk_forward_blend(
        signals, (0.0, 1.0), min_history=3, objective="brier",
    )

    output = capsys.readouterr().out
    assert "blend 0 nan nan nan nan nan" in output
    assert "selected_weights {}" in output


def test_temperature_rows_fit_only_strictly_prior_events() -> None:
    signals = [
        (
            date(2026, 10, 1),
            "polymarket_global:KLAX",
            {"low": 0.4, "high": 0.6},
            {"low": 0.5, "high": 0.5},
            "high",
            ("low", "high"),
        ),
        (
            date(2026, 10, 2),
            "polymarket_global:KLAX",
            {"low": 0.4, "high": 0.6},
            {"low": 0.5, "high": 0.5},
            "high",
            ("low", "high"),
        ),
    ]
    rows, selected = _temperature_rows(signals, min_history=1)
    assert selected[0] == pytest.approx(1.0)
    assert selected[1] < 1.0
    assert sum(rows[1][3].values()) == pytest.approx(1.0)
    assert rows[1][3]["high"] > 0.6


def test_temperature_groups_report_station_and_split(capsys) -> None:
    signals = [
        (
            date(2026, 10, 1),
            "KLAX",
            {"low": 0.4, "high": 0.6},
            {"low": 0.5, "high": 0.5},
            "high",
            ("low", "high"),
        ),
        (
            date(2026, 10, 2),
            "KSEA",
            {"low": 0.4, "high": 0.6},
            {"low": 0.5, "high": 0.5},
            "low",
            ("low", "high"),
        ),
        (
            date(2026, 10, 3),
            "KLAX",
            {"low": 0.4, "high": 0.6},
            {"low": 0.5, "high": 0.5},
            "high",
            ("low", "high"),
        ),
    ]
    rows, _ = _temperature_rows(signals, min_history=1)

    _print_temperature_groups(rows, label="station")
    station_output = capsys.readouterr().out
    assert "TEMPERATURE by station" in station_output
    assert "KLAX base 2" in station_output
    assert "KSEA temperature 1" in station_output
    assert "brier_delta_temperature_vs_base" in station_output

    _print_temperature_groups(rows, label="split")
    split_output = capsys.readouterr().out
    assert "split_date=2026-10-02" in split_output
    assert "early base 1" in split_output
    assert "late base 2" in split_output


def test_economic_report_exposes_hit_and_selection_rates() -> None:
    rows = [
        EconomicRow(
            date(2026, 11, 10),
            "KLAX",
            Trade(
                bracket="70-71",
                model_probability=0.6,
                market_probability=0.5,
                fill=0.55,
                fee=0.01,
                pnl=0.44,
                won=True,
            ),
            10.0,
        ),
        EconomicRow(
            date(2026, 11, 11),
            "KSEA",
            Trade(
                bracket="50-51",
                model_probability=0.4,
                market_probability=0.5,
                fill=0.55,
                fee=0.01,
                pnl=-0.56,
                won=False,
            ),
            20.0,
        ),
    ]

    report = _economic_report(
        rows,
        Counter({"KLAX": 2, "KSEA": 3}),
        events=5,
        min_edge=0.05,
        spread=0.02,
        fee_rate=0.05,
        by_station=True,
        bootstrap_seed=7,
    )

    assert report["events"] == 5
    assert report["trades"] == 2
    assert report["wins"] == 1
    assert report["hit_rate"] == pytest.approx(0.5)
    assert report["selection_rate"] == pytest.approx(0.4)
    assert report["cost"] == pytest.approx(1.12)
    assert report["pnl"] == pytest.approx(-0.12)
    assert report["roi"] == pytest.approx(-0.107142857)
    assert len(report["pnl_ci95"]) == 2
    assert [station["station"] for station in report["by_station"]] == ["KLAX", "KSEA"]
    assert report["by_station"][0]["selection_rate"] == pytest.approx(0.5)
    assert report["by_station"][1]["selection_rate"] == pytest.approx(1 / 3)


def test_walk_forward_report_keeps_none_sharpe_and_fill_fraction() -> None:
    summary = WalkForwardSummary(
        days=3,
        trades=2,
        wins=1,
        skipped=0,
        final_bankroll=1010.0,
        total_pnl=10.0,
        max_drawdown=5.0,
        max_drawdown_fraction=0.005,
        sharpe=None,
        halted=False,
        halt_reason=None,
    )

    report = _walk_forward_report(
        summary,
        bankroll=1000.0,
        daily_fraction=0.1,
        fill_fraction=0.7,
    )

    assert report["roi"] == pytest.approx(0.01)
    assert report["hit_rate"] == pytest.approx(0.5)
    assert report["sharpe"] is None
    assert report["fill_fraction"] == pytest.approx(0.7)
    assert report["halt_reason"] is None


def test_proper_metrics_report_handles_missing_market_scores() -> None:
    report = _proper_metrics_report(
        [0.1, 0.3],
        [(0.5, True), (0.5, False)],
        [],
        [],
    )

    assert report is not None
    assert report["rps"] == pytest.approx(0.2)
    assert report["market_rps"] is None
    assert report["calibration_pairs"] == 2
    assert _proper_metrics_report([], [], [], []) is None


def test_write_report_is_json_serializable(tmp_path) -> None:
    path = tmp_path / "reports" / "g3.json"
    _write_report(
        str(path),
        {"kind": "polyweather.g3", "values": [1.0, None], "nested": {"ok": True}},
    )

    assert path.parent.is_dir()
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "kind": "polyweather.g3",
        "nested": {"ok": True},
        "values": [1.0, None],
    }


def test_report_builders_are_strict_json_serializable() -> None:
    economic = _economic_report(
        [
            EconomicRow(
                date(2026, 11, 10),
                "KLAX",
                Trade(
                    bracket="70-71",
                    model_probability=0.6,
                    market_probability=0.5,
                    fill=0.55,
                    fee=0.01,
                    pnl=0.44,
                    won=True,
                ),
                10.0,
            ),
        ],
        Counter({"KLAX": 1}),
        events=1,
        min_edge=0.05,
        spread=0.02,
        fee_rate=0.05,
        by_station=True,
        bootstrap_seed=7,
    )
    walk_forward = _walk_forward_report(
        WalkForwardSummary(
            days=1,
            trades=1,
            wins=1,
            skipped=0,
            final_bankroll=1001.0,
            total_pnl=1.0,
            max_drawdown=0.0,
            max_drawdown_fraction=0.0,
            sharpe=None,
            halted=False,
            halt_reason=None,
        ),
        bankroll=1000.0,
        daily_fraction=0.1,
    )
    payload = {
        "economic": economic,
        "walk_forward": walk_forward,
        "g2": _proper_metrics_report(
            [0.1],
            [(0.5, True)],
            [0.2],
            [(0.5, True)],
        ),
    }

    encoded = json.dumps(payload, allow_nan=False)
    assert json.loads(encoded)["economic"]["trades"] == 1
    assert json.loads(encoded)["walk_forward"]["sharpe"] is None


def test_write_report_rejects_non_finite_values(tmp_path) -> None:
    path = tmp_path / "reports" / "bad.json"
    with pytest.raises(ValueError):
        _write_report(str(path), {"bad": float("nan")})
    assert not path.exists()
