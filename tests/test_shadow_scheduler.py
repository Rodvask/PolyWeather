from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import scripts.shadow_scheduler as scheduler


def _patch_execute(monkeypatch, report_path: Path, calls: list[dict[str, object]]) -> None:
    monkeypatch.setattr(scheduler, "_acquire_lock", lambda dsn: object())
    monkeypatch.setattr(scheduler, "_release_lock", lambda lock: None)
    monkeypatch.setattr(scheduler, "_succeeded_on", lambda dsn, target: False)
    monkeypatch.setattr(
        scheduler, "_has_shadow_decisions_on", lambda dsn, target: True
    )
    monkeypatch.setattr(scheduler, "_record_health", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        scheduler,
        "_run_cycle",
        lambda **kwargs: calls.append(kwargs) or True,
    )
    monkeypatch.setattr(
        scheduler,
        "shadow_report_path",
        lambda target, root: report_path,
    )


def _execute() -> bool:
    return scheduler._execute(
        dsn="postgresql://unused",
        target_date=None,
        horizon=2,
        statistics="highest",
        cycle_timeout=10,
    )


def test_retries_when_decisions_exist_without_report(monkeypatch, tmp_path) -> None:
    calls: list[dict[str, object]] = []
    _patch_execute(monkeypatch, tmp_path / "missing.json", calls)

    assert _execute() is True
    assert len(calls) == 1


def test_skips_when_decisions_and_report_exist(monkeypatch, tmp_path) -> None:
    calls: list[dict[str, object]] = []
    report = tmp_path / "report.json"
    expected_end = datetime.now(UTC).date() + timedelta(days=1)
    report.write_text(
        json.dumps({"end": expected_end.isoformat()}), encoding="utf-8"
    )
    _patch_execute(monkeypatch, report, calls)

    assert _execute() is True
    assert calls == []


def test_report_complete_requires_expected_horizon(tmp_path) -> None:
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"end": "2026-11-14"}), encoding="utf-8")
    assert scheduler._report_complete(report, date(2026, 11, 14))
    assert not scheduler._report_complete(report, date(2026, 11, 13))

    report.write_text("{}", encoding="utf-8")
    assert not scheduler._report_complete(report, date(2026, 11, 14))

    report.write_text("not json", encoding="utf-8")
    assert not scheduler._report_complete(report, date(2026, 11, 14))
