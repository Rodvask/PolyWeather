from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from polyweather.storage.postgres import PostgresStore
from scripts.shadow_cycle import _select_daily_runs, main

TEST_DSN = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_select_daily_runs_uses_one_complete_run_per_target() -> None:
    target = date(2099, 1, 1)
    prefix = f"test-partial-{uuid4().hex}"
    with PostgresStore(TEST_DSN) as store:
        try:
            store.conn.execute(
                "DELETE FROM prediction_runs WHERE model_version LIKE %s",
                (f"{prefix}%",),
            )
            full_id = _insert_run(
                store,
                target=target,
                version=f"{prefix}-full",
                as_of=datetime(2099, 1, 1, 1, tzinfo=UTC),
                stations=("KAAA", "KBBB"),
            )
            _insert_run(
                store,
                target=target,
                version=f"{prefix}-partial",
                as_of=datetime(2099, 1, 1, 2, tzinfo=UTC),
                stations=("KAAA",),
            )
            store.commit()

            assert _select_daily_runs(store, start=target, end=target) == [
                (full_id, target),
            ]
        finally:
            store.conn.rollback()
            store.conn.execute(
                "DELETE FROM prediction_runs WHERE model_version LIKE %s",
                (f"{prefix}%",),
            )
            store.conn.commit()


def _insert_run(
    store: PostgresStore,
    *,
    target: date,
    version: str,
    as_of: datetime,
    stations: tuple[str, ...],
) -> int:
    row = store.conn.execute(
        """
        INSERT INTO prediction_runs (
            as_of, data_cutoff, target_date, model, model_version, lead_days,
            min_samples, confidence, config_hash, config
        ) VALUES (%s, %s, %s, 'ensemble', %s, 1, 60, 0.9, %s, '{}'::jsonb)
        RETURNING run_id
        """,
        (as_of, target - timedelta(days=1), target, version, version),
    ).fetchone()
    assert row is not None
    run_id = int(row[0])
    for station in stations:
        store.conn.execute(
            """
            INSERT INTO bracket_predictions (
                run_id, station_id, statistic, market_id, bracket_label,
                bracket_kind, bracket_unit, forecast_f, probability,
                probability_lcb, features_hash
            ) VALUES (%s, %s, 'highest', %s, 'X', 'above', 'F',
                      70, 0.5, 0.4, 'test')
            """,
            (run_id, station, f"{version}-{station}"),
        )
    return run_id


def test_dry_run_includes_shadow_report(monkeypatch, capsys) -> None:
    target = date.today()
    monkeypatch.setattr(
        "sys.argv",
        [
            "shadow_cycle.py",
            "--date",
            target.isoformat(),
            "--horizon",
            "2",
            "--dry-run",
        ],
    )
    assert main() == 0
    out = capsys.readouterr().out
    report_line = next(
        line for line in out.splitlines() if "scripts/shadow_report.py" in line
    )
    assert f"report-{target.isoformat()}.json" in report_line
    assert f"--end {(target + timedelta(days=1)).isoformat()}" in report_line


def test_dry_run_can_include_calibration_candidates(monkeypatch, capsys) -> None:
    target = date.today()
    monkeypatch.setattr(
        "sys.argv",
        [
            "shadow_cycle.py",
            "--date",
            target.isoformat(),
            "--horizon",
            "2",
            "--calibration-candidates",
            "--dry-run",
        ],
    )
    assert main() == 0
    out = capsys.readouterr().out
    calibration_line = next(
        line
        for line in out.splitlines()
        if "scripts/daily_refresh.py" in line and "--calibration-latest" in line
    )
    assert f"--date {target.isoformat()}" in calibration_line
    assert "--horizon 2" in calibration_line
