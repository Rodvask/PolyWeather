from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.models import SettlementStatistic, Unit, Venue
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
    _nowcast_ladder,
    _print_nowcast_group,
    _print_proper_metrics,
    _print_support,
    _print_temperature_groups,
    _print_walk_forward_blend,
    _print_walk_forward_group,
    _proper_metrics_report,
    _support_report,
    _temperature_rows,
    _top_bin_report,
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


def _nowcast_samples() -> dict[tuple[str, date, SettlementStatistic], ForecastSample]:
    """Three prior days (-2, 0, +2 degF) and a target whose residual is +2."""
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    return {
        (station.station_id, target, SettlementStatistic.HIGHEST): ForecastSample(
            station_id=station.station_id,
            date_local=target,
            statistic=SettlementStatistic.HIGHEST,
            model="nowcast@15",
            lead_days=15,
            forecast_f=Decimal("70"),
            observed_f=Decimal("70") + Decimal(residual),
        )
        for target, residual in (
            (date(2026, 11, 1), -2),
            (date(2026, 11, 2), 0),
            (date(2026, 11, 3), 2),
            (date(2026, 11, 10), 2),
        )
    }


def _ladder_catalog() -> object:
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    return SimpleNamespace(
        ref=SimpleNamespace(date=date(2026, 11, 10), kind=SettlementStatistic.HIGHEST),
        station=station,
        brackets=tuple(
            parse_bracket_label(label, default_unit=Unit.F)
            for label in ("68-69", "70-71", "72-73", "74-75")
        ),
    )


def test_nowcast_ladder_floor_floors_zero_support_bracket() -> None:
    probabilities, _, counts = _nowcast_ladder(
        _nowcast_samples(),
        _ladder_catalog(),  # type: ignore[arg-type]
        min_samples=3,
        smoothing=0.0,
        ladder_floor=0.001,
    )
    assert counts == {"68-69": 1, "70-71": 1, "72-73": 1, "74-75": 0}
    assert probabilities["74-75"] == pytest.approx(0.001 / 1.001)
    assert probabilities["68-69"] == pytest.approx((1 / 3) / 1.001)
    assert sum(probabilities.values()) == pytest.approx(1.0)


def test_nowcast_ladder_default_is_the_production_smoothed_ladder() -> None:
    catalog = _ladder_catalog()
    probabilities, lower_bounds, _ = _nowcast_ladder(
        _nowcast_samples(),
        catalog,  # type: ignore[arg-type]
        min_samples=3,
        smoothing=1.0,
    )
    assert probabilities == {"68-69": 2 / 7, "70-71": 2 / 7, "72-73": 2 / 7, "74-75": 1 / 7}
    assert lower_bounds["74-75"] == 0.0


def test_support_report_splits_winning_log_loss_by_support() -> None:
    report = _support_report([4.34], [0.1, 0.2])
    assert report["events"] == 3
    assert report["zero_support_winners"] == 1
    assert report["supported_winners"] == 2
    assert report["zero_support_logloss"] == pytest.approx(4.34)
    assert report["supported_logloss"] == pytest.approx(0.3)
    assert report["zero_support_mean_logloss"] == pytest.approx(4.34)
    assert report["supported_mean_logloss"] == pytest.approx(0.15)
    assert report["winning_logloss_total"] == pytest.approx(4.64)

    empty = _support_report([], [])
    assert empty["events"] == 0
    assert empty["winning_logloss_total"] == 0.0
    assert empty["supported_mean_logloss"] is None
    assert empty["zero_support_mean_logloss"] is None


def test_support_report_prints_zero_support_count_and_split(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _print_support("nowcast", _support_report([4.34], [0.1, 0.2]))
    output = capsys.readouterr().out
    assert "G2 nowcast support events=3 zero_support_winners=1 supported_winners=2" in output
    assert "zero_support_logloss=4.3400 supported_logloss=0.3000" in output
    assert "supported_mean=0.1500 zero_support_mean=4.3400" in output


def test_top_bins_report_flags_a_gap_above_tolerance() -> None:
    report = _top_bin_report(
        [(0.05, False), (0.75, True), (0.85, True), (0.95, True)],
    )
    assert [item["lower"] for item in report["bins"]] == [0.7, 0.8, 0.9]
    assert report["missing_bins"] == []
    assert report["bins_present"] == 3
    assert report["complete"] is True
    assert report["tolerance"] == pytest.approx(0.05)
    assert report["bins"][0]["n"] == 1
    assert report["bins"][0]["gap"] == pytest.approx(0.25)
    assert report["bins"][0]["within"] is False
    assert report["bins"][2]["gap"] == pytest.approx(0.05)
    assert report["bins"][2]["within"] is True
    assert report["max_abs_gap"] == pytest.approx(0.25)
    assert report["within_tolerance"] is False


def test_top_bins_report_accepts_well_calibrated_top_bins() -> None:
    pairs = [
        (probability, index < hits)
        for probability, hits in ((0.75, 15), (0.85, 17), (0.95, 19))
        for index in range(20)
    ]
    report = _top_bin_report(pairs)
    assert report["within_tolerance"] is True
    assert report["max_abs_gap"] == pytest.approx(0.0)


def test_top_bin_report_default_slice_is_unchanged() -> None:
    """The default 10-bin, floor 0.7 slice keeps its existing G2 report."""
    report = _top_bin_report(
        [(0.05, False), (0.75, True), (0.85, True), (0.95, True)],
    )
    assert report == {
        "lower": 0.7,
        "upper": 1.0,
        "tolerance": 0.05,
        "bins_required": 3,
        "bins_present": 3,
        "bins": [
            {
                "lower": 0.7,
                "upper": 0.8,
                "n": 1,
                "mean_probability": 0.75,
                "observed_rate": 1.0,
                "gap": pytest.approx(0.25),
                "within": False,
            },
            {
                "lower": 0.8,
                "upper": 0.9,
                "n": 1,
                "mean_probability": 0.85,
                "observed_rate": 1.0,
                "gap": pytest.approx(0.15),
                "within": False,
            },
            {
                "lower": 0.9,
                "upper": 1.0,
                "n": 1,
                "mean_probability": 0.95,
                "observed_rate": 1.0,
                "gap": pytest.approx(0.05),
                "within": True,
            },
        ],
        "missing_bins": [],
        "complete": True,
        "max_abs_gap": pytest.approx(0.25),
        "within_tolerance": False,
    }


def test_top_bin_report_counts_a_three_bin_slice_that_overlaps_the_floor() -> None:
    """With three bins the 0.667-1.0 bin holds the floor's mass; it is present."""
    report = _top_bin_report([(0.75, True)], bins=3, floor=0.7)
    assert report["bins_required"] == 1
    assert report["bins_present"] == 1
    assert [item["lower"] for item in report["bins"]] == [pytest.approx(2 / 3)]
    assert report["missing_bins"] == []
    assert report["complete"] is True


def test_top_bin_report_counts_the_bin_that_overlaps_the_floor() -> None:
    """The 0.5-0.75 bin overlaps >=0.7, so it is required and reported."""
    report = _top_bin_report([(0.6, True)], bins=4, floor=0.7)
    assert report["bins_required"] == 2
    assert [item["lower"] for item in report["bins"]] == [0.5]
    assert report["missing_bins"] == [0.75]
    assert report["complete"] is False


def test_top_bin_report_completes_when_the_overlapping_bin_is_populated() -> None:
    report = _top_bin_report([(0.6, True), (0.9, True)], bins=4, floor=0.7)
    assert report["bins_required"] == 2
    assert [item["lower"] for item in report["bins"]] == [0.5, 0.75]
    assert report["missing_bins"] == []
    assert report["complete"] is True


def test_top_bins_report_marks_an_unpopulated_top_bin_incomplete() -> None:
    report = _top_bin_report([(0.75, index < 3) for index in range(4)])
    assert report["bins_present"] == 1
    assert report["missing_bins"] == [0.8, 0.9]
    assert report["complete"] is False
    # The populated bin is calibrated, so only the missing bin is unreported.
    assert report["within_tolerance"] is True
    assert _top_bin_report([]) is None


def test_proper_metrics_report_and_print_carry_the_top_bins_gate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pairs = [(0.75, True), (0.85, True), (0.95, True)]
    report = _print_proper_metrics("nowcast", [0.1], pairs, [0.2], pairs)
    assert report is not None
    assert report["top_bins"]["within_tolerance"] is False
    output = capsys.readouterr().out
    assert (
        "G2 nowcast top_bins=0.7-1.0 tolerance=0.05 bins=3/3 complete=true within=false" in output
    )
    assert "0.70-0.80 n=1 gap=+0.2500" in output


def test_benchmark_cli_rejects_ladder_floor_with_smoothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed",
            "--start",
            "2026-11-10",
            "--end",
            "2026-11-11",
            "--ladder-floor",
            "0.001",
            "--smoothing",
            "1.0",
        ],
    )
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == 2
    assert "cannot be combined with --smoothing" in capsys.readouterr().err


def test_benchmark_cli_rejects_non_positive_ladder_floor(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed",
            "--start",
            "2026-11-10",
            "--end",
            "2026-11-11",
            "--ladder-floor",
            "0",
        ],
    )
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == 2
    assert "--ladder-floor must be positive" in capsys.readouterr().err


def test_benchmark_cli_rejects_ladder_floor_with_student_t(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed",
            "--start",
            "2026-11-10",
            "--end",
            "2026-11-11",
            "--ladder-floor",
            "0.001",
            "--distribution",
            "student_t",
        ],
    )
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == 2
    assert "--ladder-floor does not support --distribution student_t" in capsys.readouterr().err


def test_benchmark_cli_keeps_student_t_without_a_ladder_floor(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = MagicMock()
    store.__enter__.return_value.latest_events.return_value = []
    store.__enter__.return_value.training_samples.return_value = []
    monkeypatch.setattr("scripts.benchmark_closed.PostgresStore", lambda _dsn: store)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed",
            "--start",
            "2026-11-10",
            "--end",
            "2026-11-11",
            "--distribution",
            "student_t",
        ],
    )
    assert main() == 1
    assert "no benchmark rows" in capsys.readouterr().out


def test_benchmark_cli_ladder_floor_disables_the_default_smoothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = MagicMock()
    store.__enter__.return_value.latest_events.return_value = []
    store.__enter__.return_value.training_samples.return_value = []
    monkeypatch.setattr("scripts.benchmark_closed.PostgresStore", lambda _dsn: store)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed",
            "--start",
            "2026-11-10",
            "--end",
            "2026-11-11",
            "--nowcast-cutoff",
            "15",
            "--ladder-floor",
            "0.001",
        ],
    )
    assert main() == 1
    assert "no benchmark rows" in capsys.readouterr().out


def test_proper_metrics_print_survives_a_ladder_with_no_top_bins(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A flat baseline ladder has no 0.7-1.0 mass; the gate must still print."""
    pairs = [(0.05, False), (0.09, False)]
    report = _print_proper_metrics("baseline", [0.1], pairs, [0.2], pairs)
    assert report is not None
    assert report["top_bins"]["bins_present"] == 0
    assert report["top_bins"]["max_abs_gap"] is None
    output = capsys.readouterr().out
    assert "G2 baseline top_bins=0.7-1.0" in output
    assert "bins=0/3 complete=false within=false max_abs_gap=nan" in output
