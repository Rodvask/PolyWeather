from __future__ import annotations

import json
from datetime import date

import pytest

from scripts.forward_coverage import _lock_start


def test_lock_start_reads_active_epoch(tmp_path) -> None:
    path = tmp_path / "lock.json"
    path.write_text(json.dumps({"forward_start": "2026-11-14"}), encoding="utf-8")
    assert _lock_start(path) == date(2026, 11, 14)


def test_lock_start_rejects_missing_start(tmp_path) -> None:
    path = tmp_path / "lock.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="forward_start"):
        _lock_start(path)
