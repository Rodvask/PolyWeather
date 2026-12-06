from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest

from scripts import forward_coverage
from scripts.forward_coverage import _lock_start

LOCK = Path(__file__).resolve().parents[1] / "docs" / "forward-lock-2026-12-06.json"


def test_lock_start_reads_active_epoch(tmp_path) -> None:
    path = tmp_path / "lock.json"
    path.write_text(json.dumps({"forward_start": "2026-11-14"}), encoding="utf-8")
    assert _lock_start(path) == date(2026, 11, 14)


def test_lock_start_rejects_missing_start(tmp_path) -> None:
    path = tmp_path / "lock.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="forward_start"):
        _lock_start(path)


class _ReachedDatabase(Exception):
    pass


def _refuse_database(_dsn: str) -> None:
    raise _ReachedDatabase


def _run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> None:
    monkeypatch.setattr(forward_coverage, "PostgresStore", _refuse_database)
    monkeypatch.setattr(sys, "argv", ["forward_coverage.py", *argv])
    forward_coverage.main()


def test_unstarted_lock_epoch_reaches_the_query(monkeypatch: pytest.MonkeyPatch) -> None:
    # The lock starts 2026-12-06; an earlier end must not abort the default run.
    with pytest.raises(_ReachedDatabase):
        _run(monkeypatch, "--lock", str(LOCK), "--end", "2026-12-05")


def test_explicit_inverted_range_is_still_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "--lock", str(LOCK), "--start", "2026-12-06", "--end", "2026-12-05")
    assert exc.value.code == 2
