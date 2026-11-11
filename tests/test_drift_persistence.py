from __future__ import annotations

import os
from datetime import UTC, date, datetime
from hashlib import sha256
from uuid import uuid4

import pytest

from polyweather.storage.postgres import PostgresStore

DSN = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")


def _payload() -> dict[str, object]:
    return {
        "generated_at": datetime(2026, 11, 10, 15, 0, tzinfo=UTC).isoformat(),
        "start": "2026-09-01",
        "end": "2026-11-09",
        "complete": True,
        "filters": {"stations": [], "models": [], "leads": [], "only_degraded": False},
        "windows": {"recent_days": 14, "reference_days": 28, "min_samples": 5},
        "thresholds": {"warning_mae_ratio": 1.25},
        "summary": {"scopes": 1, "ok": 1},
        "scopes": [
            {
                "station_id": "TEST:NYC",
                "model": "gfs_seamless",
                "lead_days": 1,
                "statistic": "highest",
                "status": "ok",
                "risk_multiplier": 1.0,
                "reason": "mae_ratio=1.000",
                "recent": {"n": 14, "mae": 2.0, "bias": 0.0, "rmse": 2.0},
                "reference": {"n": 28, "mae": 2.0, "bias": 0.0, "rmse": 2.0},
                "mae_ratio": 1.0,
                "mae_delta_f": 0.0,
                "bias_shift_f": 0.0,
                "bias_worsening_f": 0.0,
            }
        ],
    }


def test_record_drift_report_is_idempotent() -> None:
    assert DSN is not None
    report_hash = sha256(os.urandom(16)).hexdigest()
    try:
        with PostgresStore(DSN) as store:
            report_id, inserted = store.record_drift_report(
                _payload(),
                report_hash=report_hash,
            )
            store.commit()
            assert inserted is True
            assert store.conn.execute(
                "SELECT count(*) FROM drift_scopes WHERE report_id = %s",
                (report_id,),
            ).fetchone()[0] == 1

            second_id, second_inserted = store.record_drift_report(
                _payload(),
                report_hash=report_hash,
            )
            store.commit()
            assert second_id == report_id
            assert second_inserted is False
            assert store.conn.execute(
                "SELECT count(*) FROM drift_scopes WHERE report_id = %s",
                (report_id,),
            ).fetchone()[0] == 1
    finally:
        with PostgresStore(DSN) as store:
            store.conn.execute(
                "DELETE FROM drift_reports WHERE report_hash = %s",
                (report_hash,),
            )
            store.commit()


def test_latest_complete_drift_report_enforces_pit_and_age() -> None:
    assert DSN is not None
    report_hash = sha256(os.urandom(16)).hexdigest()
    payload = _payload()
    payload["start"] = "2029-12-01"
    payload["end"] = "2030-01-02"
    payload["generated_at"] = datetime(2030, 1, 3, 6, 0, tzinfo=UTC).isoformat()
    try:
        with PostgresStore(DSN) as store:
            report_id, inserted = store.record_drift_report(
                payload,
                report_hash=report_hash,
            )
            store.commit()
            assert inserted is True

            latest = store.latest_complete_drift_report(
                as_of=date(2030, 1, 3),
                max_age_days=3,
            )
            assert latest is not None
            latest_payload, latest_hash = latest
            assert latest_hash == report_hash
            assert latest_payload["end"] == "2030-01-02"
            assert len(latest_payload["scopes"]) == 1

            assert store.latest_complete_drift_report(
                as_of=date(2030, 1, 2),
                max_age_days=3,
            ) is None
            assert store.latest_complete_drift_report(
                as_of=date(2030, 1, 13),
                max_age_days=3,
            ) is None
    finally:
        with PostgresStore(DSN) as store:
            store.conn.execute(
                "DELETE FROM drift_reports WHERE report_hash = %s",
                (report_hash,),
            )
            store.commit()


def test_residual_loader_excludes_labels_computed_after_as_of() -> None:
    assert DSN is not None
    station = f"TEST:PIT:{uuid4().hex[:8]}"
    target = date(2031, 2, 1)
    model = "gfs_seamless"
    with PostgresStore(DSN) as store:
        try:
            store.conn.execute(
                """
                INSERT INTO previous_daily_forecasts (
                    station_id, model, lead_days, date_local, statistic, value,
                    unit, hour_count, source, fetched_at
                ) VALUES (%s, %s, 1, %s, 'highest', 55, 'F', 24,
                          'open_meteo_previous_runs', now())
                """,
                (station, model, target),
            )
            for value, computed_at, parser in (
                (50, datetime(2031, 2, 2, 10, 0, tzinfo=UTC), "pit_v1"),
                (60, datetime(2031, 2, 3, 10, 0, tzinfo=UTC), "pit_v2"),
            ):
                store.conn.execute(
                    """
                    INSERT INTO settlement_labels (
                        station_id, date_local, statistic, source, input_source,
                        value, unit, bracket, report_count, routine_report_count,
                        parser_version, computed_at
                    ) VALUES (%s, %s, 'highest', 'metar_routine', 'test', %s, 'F',
                              '', 1, 1, %s, %s)
                    """,
                    (station, target, value, parser, computed_at),
                )
            store.commit()
            from polyweather.models.drift_data import load_residual_points

            early = load_residual_points(
                store,
                start=target,
                end=target,
                stations=[station],
                models=[model],
                leads={1},
                label_as_of=datetime(2031, 2, 2, 14, 0, tzinfo=UTC),
            )[0]
            late = load_residual_points(
                store,
                start=target,
                end=target,
                stations=[station],
                models=[model],
                leads={1},
                label_as_of=datetime(2031, 2, 4, 14, 0, tzinfo=UTC),
            )[0]
            key = (station, model, 1, "highest")
            assert early[key][0].error_f == pytest.approx(5.0)
            assert late[key][0].error_f == pytest.approx(-5.0)
        finally:
            store.conn.rollback()
            store.conn.execute(
                "DELETE FROM settlement_labels WHERE station_id = %s",
                (station,),
            )
            store.conn.execute(
                "DELETE FROM previous_daily_forecasts WHERE station_id = %s",
                (station,),
            )
            store.commit()
