from __future__ import annotations

from datetime import UTC, datetime

from polyweather.ops.health import DEFAULT_THRESHOLDS
from scripts.ops_dashboard import _duration, _missing_source_health, render_html


def _report() -> dict:
    return {
        "generated_at": "2026-11-12T12:00:00+00:00",
        "window": {
            "start": "2026-11-11T12:00:00+00:00",
            "end": "2026-11-12T12:00:00+00:00",
            "hours": 24.0,
            "warmup_minutes": 10.0,
        },
        "summary": {"healthy": False, "critical": 1, "warning": 0, "ok": 0},
        "health": [
            {
                "source": "<clob>",
                "status": "ok",
                "last_ts": "2026-11-12T11:59:00+00:00",
                "age_s": 60.0,
                "max_age_s": 600.0,
                "optional": False,
                "issue": "source <stale>",
                "severity": "critical",
            },
        ],
        "coverage": {"quote_ticks": 1234, "bracket_predictions": 2244},
        "latest": {"quote": None},
        "gaps": {
            "quotes": {
                "rows": 1,
                "n_gaps": 0,
                "p50_s": 0.0,
                "p95_s": 0.0,
                "p99_s": 0.0,
                "max_s": 0.0,
                "gt_5s": 0,
                "gt_120s": 0,
            },
            "books": {
                "rows": 1,
                "n_gaps": 0,
                "p50_s": 0.0,
                "p95_s": 0.0,
                "p99_s": 0.0,
                "max_s": 0.0,
                "gt_5s": 0,
                "gt_120s": 0,
            },
        },
    }


def test_duration_formats_boundaries() -> None:
    assert _duration(None) == "—"
    assert _duration(-5) == "-5.0s"
    assert _duration(59.9) == "59.9s"
    assert _duration(60) == "1.0m"
    assert _duration(3600) == "1.0h"
    assert _duration(86_400) == "1.0d"


def test_render_escapes_untrusted_values() -> None:
    rendered = render_html(_report())
    assert "&lt;clob&gt;" in rendered
    assert "&lt;stale&gt;" in rendered
    assert "critical" in rendered
    assert "quote_ticks" in rendered
    assert "1,234" in rendered


def test_dashboard_report_has_stable_shape() -> None:
    report = _report()
    report["generated_at"] = datetime(2026, 11, 12, tzinfo=UTC).isoformat()
    assert render_html(report).startswith("<!doctype html>")


def test_render_marks_warnings_as_degraded() -> None:
    report = _report()
    report["summary"] = {"healthy": True, "critical": 0, "warning": 2, "ok": 1}
    rendered = render_html(report)
    assert ">degraded</span>" in rendered
    assert "pill warning" in rendered


def test_missing_source_uses_its_threshold_severity() -> None:
    warning = _missing_source_health("forecasts", DEFAULT_THRESHOLDS["forecasts"])
    critical = _missing_source_health("clob", DEFAULT_THRESHOLDS["clob"])
    assert warning["severity"] == "warning"
    assert warning["max_age_s"] == 43_200
    assert critical["severity"] == "critical"
    assert critical["max_age_s"] == 600
