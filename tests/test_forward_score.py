from __future__ import annotations

from datetime import UTC, date, datetime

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


def test_forward_status_requires_a_current_primary_run() -> None:
    required = date(2026, 11, 10)
    assert _status(_payload(), required_target=required) == "ok"
    assert _status(_payload("2026-11-09"), required_target=required) == "degraded"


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
