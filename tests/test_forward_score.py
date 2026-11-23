from __future__ import annotations

from datetime import UTC, date, datetime

from polyweather.domain.stations import initial_stations
from scripts import forward_score
from scripts.forward_score import _status, latest_complete_target


def _payload(target: str = "2026-11-10") -> dict[str, object]:
    return {
        "status": "ok",
        "runs": [{"role": "primary", "target_date": target}],
        "aggregate": [{"role": "primary", "metrics": {"n": 11}}],
    }


def test_latest_complete_target_waits_for_pacific_day() -> None:
    assert latest_complete_target(datetime(2026, 11, 11, 7, 59, tzinfo=UTC)) == date(
        2026, 11, 9
    )
    assert latest_complete_target(datetime(2026, 11, 11, 8, 0, tzinfo=UTC)) == date(
        2026, 11, 10
    )


def test_missing_pairs_require_post_close_confirmation(monkeypatch) -> None:
    class _Result:
        def __init__(self, rows: list[tuple[object, ...]]) -> None:
            self.rows = rows

        def fetchall(self) -> list[tuple[object, ...]]:
            return self.rows

        def fetchone(self) -> tuple[object, ...] | None:
            return self.rows[0] if self.rows else None

    class _Conn:
        def execute(self, sql: str, params: tuple[object, ...]) -> _Result:
            if "FROM settlement_labels" in sql:
                return _Result(
                    [
                        (station.station_id, statistic)
                        for station in initial_stations()
                        for statistic in ("highest", "lowest")
                    ]
                )
            return _Result([(1,)] if params[0] == "KLAX" else [])

    class _Store:
        def __init__(self, _dsn: str) -> None:
            self.conn = _Conn()

        def __enter__(self) -> _Store:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(forward_score, "PostgresStore", _Store)
    missing = forward_score._missing_label_pairs("dsn", date(2026, 11, 10))
    expected = sorted(
        (station.station_id, statistic)
        for station in initial_stations()
        if station.icao != "KLAX"
        for statistic in ("highest", "lowest")
    )
    assert missing == expected


def test_forward_status_requires_a_current_primary_run() -> None:
    required = date(2026, 11, 10)
    assert _status(_payload(), required_target=required) == "ok"
    assert _status(_payload("2026-11-09"), required_target=required) == "degraded"


def test_forward_status_allows_no_target_before_epoch() -> None:
    assert _status(_payload(), required_target=None) == "ok"
    payload = _payload()
    payload["status"] = "no_settled_predictions"
    assert _status(payload, required_target=None) == "ok"
    payload["status"] = "error"
    assert _status(payload, required_target=None) == "degraded"


def test_forward_status_requires_complete_inputs() -> None:
    payload = _payload()
    assert (
        _status(payload, required_target=date(2026, 11, 10), labels_complete=False)
        == "degraded"
    )
    assert (
        _status(payload, required_target=date(2026, 11, 10), predictions_complete=False)
        == "degraded"
    )


def test_forward_status_requires_primary_aggregate_metrics() -> None:
    payload = _payload()
    payload["aggregate"] = [{"role": "secondary", "metrics": {"n": 11}}]
    assert _status(payload, required_target=date(2026, 11, 10)) == "degraded"

    payload["aggregate"] = [{"role": "primary", "metrics": {"n": 0}}]
    assert _status(payload, required_target=date(2026, 11, 10)) == "degraded"


def test_degraded_report_keeps_last_successful_snapshot(tmp_path) -> None:
    latest = tmp_path / "latest.json"
    latest.write_text("{}\n")
    assert forward_score._report_destination(latest, "ok") == latest
    assert (
        forward_score._report_destination(latest, "degraded")
        == tmp_path / "latest.degraded.json"
    )
    missing = tmp_path / "missing.json"
    assert forward_score._report_destination(missing, "degraded") == missing


def test_primary_run_ids_use_required_target_and_lock(monkeypatch, tmp_path) -> None:
    lock = tmp_path / "lock.json"
    lock.write_text('{"primary_model_version": "nowcast-test"}')

    class _Result:
        def fetchall(self) -> list[tuple[int]]:
            return [(327,), (328,)]

    class _Conn:
        def execute(self, _sql: str, _params: tuple[object, ...]) -> _Result:
            return _Result()

    class _Store:
        def __init__(self, _dsn: str) -> None:
            self.conn = _Conn()

        def __enter__(self) -> _Store:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(forward_score, "PostgresStore", _Store)
    ids = forward_score._primary_run_ids_for_target(
        "dsn",
        date(2026, 11, 11),
        lock,
    )
    assert ids == {327, 328}
