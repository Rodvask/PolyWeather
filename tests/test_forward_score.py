from __future__ import annotations

from datetime import date

from scripts.forward_score import _status


def _payload(target: str = "2026-11-10") -> dict[str, object]:
    return {
        "status": "ok",
        "runs": [{"role": "primary", "target_date": target}],
        "aggregate": [{"role": "primary", "metrics": {"n": 11}}],
    }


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
