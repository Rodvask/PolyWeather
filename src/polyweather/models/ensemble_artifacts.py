"""Canonical bundles for equal-weight residual ensembles.

The registry stores one artifact hash per model version. An ensemble therefore
gets its own bundle hash and records every component artifact hash inside both
the bundle and the registry config.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from polyweather.models.artifacts import (
    ModelArtifact,
    load_model_artifact,
    resolve_artifact_path,
)

ENSEMBLE_ARTIFACT_SCHEMA = 1
ENSEMBLE_MODEL_FAMILY = "equal_weight_residual_ensemble"


@dataclass(frozen=True, slots=True)
class ComponentArtifact:
    model: str
    path: Path
    artifact: ModelArtifact


@dataclass(frozen=True, slots=True)
class EnsembleArtifact:
    model_version: str
    data_cutoff: date
    components: tuple[ComponentArtifact, ...]
    config: dict[str, Any]
    sha256: str

    @property
    def lead_days(self) -> int:
        return int(self.config["lead_days"])

    @property
    def n_samples(self) -> int:
        return int(self.config.get("n_samples", 0))


def _component_payload(component: ComponentArtifact) -> dict[str, Any]:
    return {
        "model": component.model,
        "model_version": component.artifact.model_version,
        "artifact_path": str(component.path.resolve()),
        "artifact_sha256": component.artifact.sha256,
        "data_cutoff": component.artifact.data_cutoff.isoformat(),
        "lead_days": int(component.artifact.config.get("lead_days", 0)),
    }


def _validate_components(components: tuple[ComponentArtifact, ...]) -> int:
    if len(components) < 2:
        raise ValueError("an ensemble needs at least two component artifacts")
    models = [component.model.strip() for component in components]
    if any(not model for model in models):
        raise ValueError("component model names must be non-empty")
    if len(set(models)) != len(models):
        raise ValueError("component models must be unique")
    cutoffs = {component.artifact.data_cutoff for component in components}
    if len(cutoffs) != 1:
        raise ValueError("component artifacts must share one data_cutoff")
    leads = {int(component.artifact.config.get("lead_days", 0)) for component in components}
    if len(leads) != 1 or next(iter(leads)) < 1:
        raise ValueError("component artifacts must share one positive lead_days")
    for component in components:
        if component.artifact.config.get("model") != component.model:
            raise ValueError(
                f"component model={component.model!r} does not match artifact "
                f"model={component.artifact.config.get('model')!r}",
            )
    return next(iter(leads))


def write_ensemble_artifact(
    path: str | Path,
    *,
    model_version: str,
    components: tuple[ComponentArtifact, ...],
    config: dict[str, Any],
) -> str:
    """Write a canonical ensemble bundle and return its SHA-256."""
    if not model_version.strip():
        raise ValueError("model_version must be non-empty")
    lead_days = _validate_components(components)
    cutoffs = {component.artifact.data_cutoff for component in components}
    bundle_cutoff = next(iter(cutoffs))
    payload_config = dict(config)
    if (
        "data_cutoff" in payload_config
        and date.fromisoformat(
            str(payload_config["data_cutoff"]),
        )
        != bundle_cutoff
    ):
        raise ValueError("config data_cutoff does not match component artifacts")
    if int(payload_config.get("lead_days", lead_days)) != lead_days:
        raise ValueError("config lead_days does not match component artifacts")
    payload_config["data_cutoff"] = bundle_cutoff.isoformat()
    payload_config["lead_days"] = lead_days
    payload = {
        "artifact_schema": ENSEMBLE_ARTIFACT_SCHEMA,
        "model_family": ENSEMBLE_MODEL_FAMILY,
        "model_version": model_version,
        "data_cutoff": bundle_cutoff.isoformat(),
        "config": payload_config,
        "components": [
            _component_payload(component) for component in sorted(components, key=lambda c: c.model)
        ],
    }
    data = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def load_ensemble_artifact(path: str | Path) -> EnsembleArtifact:
    source = Path(path)
    raw = source.read_bytes()
    payload = json.loads(raw)
    if payload.get("artifact_schema") != ENSEMBLE_ARTIFACT_SCHEMA:
        raise ValueError(
            f"unsupported ensemble artifact schema: {payload.get('artifact_schema')!r}",
        )
    family = payload.get("model_family")
    if family != ENSEMBLE_MODEL_FAMILY:
        raise ValueError(f"unsupported ensemble model family: {family!r}")
    model_version = str(payload.get("model_version") or "")
    if not model_version:
        raise ValueError("ensemble artifact has no model_version")
    config = dict(payload.get("config") or {})
    payload_cutoff = date.fromisoformat(str(payload["data_cutoff"]))
    if (
        "data_cutoff" in config
        and date.fromisoformat(
            str(config["data_cutoff"]),
        )
        != payload_cutoff
    ):
        raise ValueError("ensemble config data_cutoff does not match the bundle")
    components: list[ComponentArtifact] = []
    for item in payload.get("components", []):
        component_path = resolve_artifact_path(item["artifact_path"])
        if not component_path.is_absolute():
            component_path = source.parent / component_path
        artifact = load_model_artifact(component_path)
        expected_sha = str(item["artifact_sha256"])
        if artifact.sha256 != expected_sha:
            raise ValueError(
                f"component {item.get('model')!r} sha256 does not match the bundle",
            )
        model_name = str(item["model"])
        if artifact.config.get("model") != model_name:
            raise ValueError(f"component model={model_name!r} does not match its artifact")
        if artifact.model_version != str(item["model_version"]):
            raise ValueError(f"component model_version mismatch for {model_name!r}")
        if artifact.data_cutoff != payload_cutoff:
            raise ValueError(f"component {model_name!r} data_cutoff does not match bundle")
        if (
            "data_cutoff" in item
            and date.fromisoformat(
                str(item["data_cutoff"]),
            )
            != artifact.data_cutoff
        ):
            raise ValueError(f"component {model_name!r} declared cutoff is inconsistent")
        if "lead_days" in item and int(item["lead_days"]) != int(
            artifact.config.get("lead_days", 0),
        ):
            raise ValueError(f"component {model_name!r} declared lead is inconsistent")
        components.append(
            ComponentArtifact(model=model_name, path=component_path, artifact=artifact)
        )
    component_tuple = tuple(components)
    if len(component_tuple) < 2:
        raise ValueError("ensemble artifact has fewer than two components")
    _validate_components(component_tuple)
    if int(config.get("lead_days", 0)) != int(
        component_tuple[0].artifact.config.get("lead_days", 0),
    ):
        raise ValueError("ensemble config lead_days does not match components")
    return EnsembleArtifact(
        model_version=model_version,
        data_cutoff=payload_cutoff,
        components=component_tuple,
        config=config,
        sha256=hashlib.sha256(raw).hexdigest(),
    )
