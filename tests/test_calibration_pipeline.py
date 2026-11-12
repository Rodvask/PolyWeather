from __future__ import annotations

import sys

import pytest

from scripts import walk_forward_ensemble


def test_artifact_output_rejects_forward_holdout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "walk_forward_ensemble.py",
            "--end",
            "2026-11-10",
            "--artifact-out",
            "/tmp/calibration.json",
            "--model-version",
            "cal-test",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        walk_forward_ensemble.main()
    assert exc.value.code == 2


def test_artifact_output_requires_model_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "walk_forward_ensemble.py",
            "--artifact-out",
            "/tmp/calibration.json",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        walk_forward_ensemble.main()
    assert exc.value.code == 2
