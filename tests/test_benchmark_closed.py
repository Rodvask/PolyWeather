from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal

import pytest

from polyweather.domain.models import SettlementStatistic, Venue
from polyweather.domain.stations import require_station
from polyweather.models.baseline import ForecastSample
from scripts.benchmark_closed import (
    _build_nowcast_samples,
    _cluster_bootstrap_delta,
    _logit_blend,
    _market_entropy,
    _print_nowcast_group,
    _print_temperature_groups,
    _print_walk_forward_blend,
    _print_walk_forward_group,
    _temperature_rows,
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
