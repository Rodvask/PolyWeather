from pathlib import Path

from polyweather.models.artifacts import resolve_artifact_path


def test_existing_path_is_unchanged(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.json"
    artifact.write_text("{}", encoding="utf-8")

    assert resolve_artifact_path(artifact) == artifact


def test_maps_stale_absolute_path_under_current_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "artifacts"
    artifact = root / "models" / "model.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("ARTIFACTS_DIR", str(root))

    resolved = resolve_artifact_path("/old/project/artifacts/models/model.json")

    assert resolved == artifact


def test_maps_relative_path_under_current_root(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "artifacts"
    artifact = root / "models" / "model.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("ARTIFACTS_DIR", str(root))

    assert resolve_artifact_path("models/model.json") == artifact
    assert resolve_artifact_path("artifacts/models/model.json") == artifact


def test_missing_path_is_returned_for_the_caller(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    missing = tmp_path / "missing.json"

    assert resolve_artifact_path(missing) == missing
