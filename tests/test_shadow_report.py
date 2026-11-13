"""Tests for shadow performance aggregation."""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from decimal import Decimal

import pytest

from polyweather.ops.shadow_report import (
    ShadowReportRow,
    shadow_report_path,
    summarize_shadow,
)
from scripts.shadow_report import main

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def _row(
    *,
    station: str = "KLAX",
    target: date = date(2026, 11, 10),
    decision: str = "BUY",
    outcome: bool | None = True,
    notional: str = "10",
    fee: str = "0.5",
    pnl: str | None = "9.5",
    edge: str = "0.10",
) -> ShadowReportRow:
    return ShadowReportRow(
        run_id=1,
        logic_version=4,
        target_date=target,
        station_id=station,
        decision=decision,
        outcome=outcome,
        fill_notional=Decimal(notional),
        fill_fee=Decimal(fee),
        pnl=Decimal(pnl) if pnl is not None else None,
        net_edge=Decimal(edge),
    )


def test_settled_and_unsettled_buys_are_separated() -> None:
    rows = [
        _row(),
        _row(outcome=None, pnl=None, edge="0.20"),
        _row(decision="NO_EDGE", outcome=True, pnl=None, edge="0.01"),
    ]
    summary = summarize_shadow(rows)["overall"]  # type: ignore[index]
    assert summary["decisions"] == 3
    assert summary["settled_decisions"] == 2
    assert summary["unsettled_decisions"] == 1
    assert summary["by_decision"] == {"BUY": 2, "NO_EDGE": 1}
    assert summary["buys"] == 2
    assert summary["settled_buys"] == 1
    assert summary["unresolved_buys"] == 1
    assert summary["wins"] == 1
    assert summary["win_rate"] == 1.0
    assert summary["cost"] == 21.0
    assert summary["settled_cost"] == 10.5
    assert summary["fees"] == 1.0
    assert summary["pnl"] == 9.5
    assert summary["roi"] == 9.5 / 10.5
    assert summary["avg_net_edge"] == 0.15


def test_loss_and_no_buys() -> None:
    summary = summarize_shadow(
        [
            _row(decision="NO_EDGE", outcome=False, pnl=None),
        ]
    )["overall"]  # type: ignore[index]
    assert summary["buys"] == 0
    assert summary["settled_buys"] == 0
    assert summary["roi"] == 0.0
    assert summary["pnl"] == 0.0


def test_groups_by_logic_version() -> None:
    rows = [
        _row(),
        _row(outcome=False, pnl="-10.5"),
    ]
    rows[1] = ShadowReportRow(
        run_id=2,
        logic_version=3,
        target_date=rows[1].target_date,
        station_id=rows[1].station_id,
        decision=rows[1].decision,
        outcome=rows[1].outcome,
        fill_notional=rows[1].fill_notional,
        fill_fee=rows[1].fill_fee,
        pnl=rows[1].pnl,
        net_edge=rows[1].net_edge,
    )
    report = summarize_shadow(rows)
    versions = report["by_logic_version"]  # type: ignore[index]
    assert set(versions) == {"3", "4"}
    assert versions["4"]["wins"] == 1
    assert versions["3"]["wins"] == 0
    assert report["overall"]["decisions"] == 2  # type: ignore[index]


def test_groups_by_station_and_date() -> None:
    rows = [
        _row(station="KLAX", target=date(2026, 11, 10)),
        _row(station="KMIA", target=date(2026, 11, 10)),
        _row(station="KLAX", target=date(2026, 11, 11)),
    ]
    report = summarize_shadow(rows)
    stations = report["by_station"]  # type: ignore[index]
    dates = report["by_target_date"]  # type: ignore[index]
    assert set(stations) == {"KLAX", "KMIA"}
    assert stations["KLAX"]["decisions"] == 2
    assert set(dates) == {"2026-11-10", "2026-11-11"}
    assert dates["2026-11-10"]["decisions"] == 2


def test_empty_report_is_zero() -> None:
    summary = summarize_shadow([])["overall"]  # type: ignore[index]
    assert summary["decisions"] == 0
    assert summary["buys"] == 0
    assert summary["roi"] == 0.0
    assert summary["by_decision"] == {}


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_cli_json_out_writes_nested_report(tmp_path, monkeypatch) -> None:
    assert TEST_DSN is not None
    report_path = tmp_path / "nested" / "shadow.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "shadow_report.py",
            "--dsn",
            TEST_DSN,
            "--end",
            "2099-01-01",
            "--json-out",
            str(report_path),
        ],
    )
    assert main() == 0
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert "overall" in payload
    assert payload["overall"]["decisions"] >= 0
    assert payload["end"] == "2099-01-01"
    assert payload["start"] is None
    assert not report_path.with_name(report_path.name + ".tmp").exists()


def test_report_path_is_canonical(tmp_path) -> None:
    assert shadow_report_path(date(2026, 11, 13), tmp_path) == (
        tmp_path / "artifacts" / "shadow" / "report-2026-11-13.json"
    )
