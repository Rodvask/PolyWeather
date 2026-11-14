from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from polyweather.storage import payload_hash
from scripts.forward_epoch import build_manifest


def _model(version: str, cutoff: date) -> dict[str, object]:
    return {
        "model_version": version,
        "model_family": "test_family",
        "data_cutoff": cutoff.isoformat(),
        "artifact_sha256": "abc",
    }


def test_build_manifest_hashes_contents_and_marks_primary() -> None:
    manifest = build_manifest(
        [_model("secondary", date(2026, 11, 12)), _model("primary", date(2026, 11, 12))],
        forward_start=date(2026, 11, 14),
        primary="primary",
        locked_at=datetime(2026, 11, 14, 7, tzinfo=UTC),
    )

    declared = manifest.pop("manifest_sha256")
    assert declared == payload_hash(manifest)
    assert manifest["forward_start"] == "2026-11-14"
    assert manifest["primary_model_version"] == "primary"
    assert [row["role"] for row in manifest["models"]] == ["primary", "secondary"]


def test_build_manifest_rejects_cutoff_on_or_after_start() -> None:
    with pytest.raises(ValueError, match="not before epoch start"):
        build_manifest(
            [_model("primary", date(2026, 11, 14))],
            forward_start=date(2026, 11, 14),
            primary="primary",
            locked_at=datetime(2026, 11, 14, 7, tzinfo=UTC),
        )


def test_build_manifest_requires_primary_in_models() -> None:
    with pytest.raises(ValueError, match="is not in the model list"):
        build_manifest(
            [_model("secondary", date(2026, 11, 12))],
            forward_start=date(2026, 11, 14),
            primary="primary",
            locked_at=datetime(2026, 11, 14, 7, tzinfo=UTC),
        )
