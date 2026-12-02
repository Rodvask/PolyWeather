"""JSON artifacts for fitted research models.

The baseline is a deterministic bag of residual samples. Persisting the fitted
groups makes a prediction run reproducible without re-reading the training
window, while keeping the artifact inspectable and dependency-free.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from polyweather.domain.models import SettlementStatistic
from polyweather.models.baseline import EmpiricalResidualModel, ResidualGroup, ResidualKey

ARTIFACT_SCHEMA = 1
MODEL_FAMILY = "empirical_residual_baseline"
NOWCAST_MODEL_FAMILY = "metar_nowcast_empirical_residual"
# The epsilon-floored nowcast challenger reuses the nowcast residual groups but
# is a separate, non-promotable family so its ladder can never be selected as
# the production nowcast artifact or the locked primary.
NOWCAST_FLOOR_MODEL_FAMILY = "metar_nowcast_epsilon_floor"
MODEL_FAMILIES = frozenset(
    {MODEL_FAMILY, NOWCAST_MODEL_FAMILY, NOWCAST_FLOOR_MODEL_FAMILY},
)


def resolve_artifact_path(value: str | Path) -> Path:
    """Resolve a registry path that may have been created in another root.

    Artifacts registered by a host install store absolute paths such as
    ``/home/user/PolyWeather/artifacts/models/x.json``. In a container the
    same file lives under ``/app/artifacts``. If the stored path is missing,
    preserve the suffix after ``artifacts`` (or the basename as a last resort)
    under ``ARTIFACTS_DIR``. A future path is returned unchanged so the caller
    can report the actual missing location.
    """
    path = Path(value)
    if path.is_file():
        return path
    root = Path(os.environ.get("ARTIFACTS_DIR", "artifacts"))
    if path.is_absolute():
        parts = path.parts
        if "artifacts" in parts:
            index = len(parts) - 1 - parts[::-1].index("artifacts")
            candidate = root.joinpath(*parts[index + 1 :])
            if candidate.is_file():
                return candidate
    else:
        parts = path.parts
        candidate = (
            root.joinpath(*parts[1:])
            if parts and parts[0] == "artifacts"
            else root / path
        )
        if candidate.is_file():
            return candidate
    candidate = root / path.name
    if candidate.is_file():
        return candidate
    return path


@dataclass(frozen=True, slots=True)
class ModelArtifact:
    model: EmpiricalResidualModel
    model_version: str
    model_family: str
    data_cutoff: date
    config: dict[str, Any]
    sha256: str

    @property
    def n_samples(self) -> int:
        return int(self.config.get("n_samples", 0))


def _group_payload(key: ResidualKey, group: ResidualGroup) -> dict[str, Any]:
    return {
        "station_id": key.station_id,
        "statistic": key.statistic.value,
        "model": key.model,
        "lead_days": key.lead_days,
        "month": key.month,
        "bias": str(group.bias),
        "residuals": [str(value) for value in group.residuals],
    }


def _group_sort_key(item: tuple[ResidualKey, ResidualGroup]) -> tuple[str, str, str, int, int]:
    key = item[0]
    return (
        key.station_id,
        key.statistic.value,
        key.model,
        key.lead_days,
        key.month or 0,
    )


def write_model_artifact(
    path: str | Path,
    *,
    model: EmpiricalResidualModel,
    model_version: str,
    data_cutoff: date,
    config: dict[str, Any],
    model_family: str = MODEL_FAMILY,
) -> str:
    """Write a canonical artifact and return the SHA-256 of the file bytes."""
    if not model_version.strip():
        raise ValueError("model_version must be non-empty")
    if model_family not in MODEL_FAMILIES:
        raise ValueError(f"unsupported model family: {model_family!r}")
    payload = {
        "artifact_schema": ARTIFACT_SCHEMA,
        "model_family": model_family,
        "model_version": model_version,
        "data_cutoff": data_cutoff.isoformat(),
        "config": config,
        "groups": [
            _group_payload(key, group)
            for key, group in sorted(model.groups.items(), key=_group_sort_key)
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


def load_model_artifact(
    path: str | Path,
    *,
    allowed_families: Iterable[str] = (MODEL_FAMILY,),
) -> ModelArtifact:
    source = Path(path)
    raw = source.read_bytes()
    payload = json.loads(raw)
    if payload.get("artifact_schema") != ARTIFACT_SCHEMA:
        raise ValueError(f"unsupported artifact schema: {payload.get('artifact_schema')!r}")
    family = payload.get("model_family")
    allowed = frozenset(allowed_families)
    if family not in allowed:
        raise ValueError(
            f"unsupported model family: {family!r}; expected one of {sorted(allowed)}",
        )
    model_version = str(payload.get("model_version") or "")
    if not model_version:
        raise ValueError("artifact has no model_version")

    groups: dict[ResidualKey, ResidualGroup] = {}
    for item in payload.get("groups", []):
        key = ResidualKey(
            station_id=str(item["station_id"]),
            statistic=SettlementStatistic(item["statistic"]),
            model=str(item["model"]),
            lead_days=int(item["lead_days"]),
            month=None if item.get("month") is None else int(item["month"]),
        )
        groups[key] = ResidualGroup(
            residuals=tuple(Decimal(value) for value in item.get("residuals", [])),
            bias=Decimal(item["bias"]),
        )
    if not groups:
        raise ValueError("artifact has no residual groups")
    config = dict(payload.get("config") or {})
    return ModelArtifact(
        model=EmpiricalResidualModel(groups=groups),
        model_version=model_version,
        model_family=family,
        data_cutoff=date.fromisoformat(payload["data_cutoff"]),
        config=config,
        sha256=hashlib.sha256(raw).hexdigest(),
    )
