"""Derived artifact for the epsilon-floored nowcast challenger track.

The challenger shares its source model's residual groups; only the ladder
construction differs: ``p_i = max(c_i/N, eps) / sum_j max(c_j/N, eps)`` with no
Laplace pseudo-count instead of the production smoothing. Writing it as its own
artifact under its own ``model_version`` and family keeps the source artifact,
its registry row and any forward-lock manifest byte-identical.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from polyweather.models.artifacts import (
    NOWCAST_FLOOR_MODEL_FAMILY,
    NOWCAST_MODEL_FAMILY,
    ModelArtifact,
    write_model_artifact,
)
from polyweather.models.baseline import EmpiricalResidualModel

DEFAULT_LADDER_FLOOR = 1e-3


@dataclass(frozen=True, slots=True)
class ChallengerArtifact:
    model: EmpiricalResidualModel
    model_version: str
    model_family: str
    data_cutoff: date
    ladder_floor: float
    config: dict[str, Any]
    sha256: str


def floor_suffix(ladder_floor: float) -> str:
    """Return the version suffix that encodes ``ladder_floor`` exactly."""
    if not 0.0 < ladder_floor < 1.0:
        raise ValueError(f"ladder_floor must be in (0, 1), got {ladder_floor}")
    mantissa, exponent = f"{ladder_floor:e}".split("e")
    return f"floor{mantissa.rstrip('0').rstrip('.')}e{int(exponent)}"


def challenger_model_version(
    source_version: str,
    ladder_floor: float = DEFAULT_LADDER_FLOOR,
) -> str:
    """Return the challenger version name derived from a source version."""
    if not source_version.strip():
        raise ValueError("source model_version must be non-empty")
    return f"{source_version}-{floor_suffix(ladder_floor)}"


def write_challenger_artifact(
    source: ModelArtifact,
    *,
    path: str | Path,
    ladder_floor: float = DEFAULT_LADDER_FLOOR,
) -> ChallengerArtifact:
    """Write a floored copy of a nowcast artifact and return its handle."""
    if source.model_family != NOWCAST_MODEL_FAMILY:
        raise ValueError(
            "a nowcast artifact is required to derive the challenger, got "
            f"model_family={source.model_family!r}",
        )
    model_version = challenger_model_version(source.model_version, ladder_floor)
    config = {
        **source.config,
        "model_family": NOWCAST_FLOOR_MODEL_FAMILY,
        "model_version": model_version,
        "ladder_floor": ladder_floor,
        "base_model_version": source.model_version,
        "base_artifact_sha256": source.sha256,
    }
    sha256 = write_model_artifact(
        path,
        model=source.model,
        model_version=model_version,
        data_cutoff=source.data_cutoff,
        config=config,
        model_family=NOWCAST_FLOOR_MODEL_FAMILY,
    )
    return ChallengerArtifact(
        model=source.model,
        model_version=model_version,
        model_family=NOWCAST_FLOOR_MODEL_FAMILY,
        data_cutoff=source.data_cutoff,
        ladder_floor=ladder_floor,
        config=config,
        sha256=sha256,
    )
