#!/usr/bin/env python
"""Emit baseline bracket probabilities for one target date's live catalogs."""

from __future__ import annotations

import argparse
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from polyweather.domain.catalog import build_catalogs, select_preferred_catalogs
from polyweather.domain.models import SettlementStatistic
from polyweather.domain.predictions import BracketPrediction, PredictionRun, book_quote_is_stale
from polyweather.domain.stations import initial_stations
from polyweather.features.nowcast import local_cutoff_utc, observed_so_far_f
from polyweather.models.artifacts import (
    MODEL_FAMILY,
    NOWCAST_FLOOR_MODEL_FAMILY,
    NOWCAST_MODEL_FAMILY,
    ModelArtifact,
    load_model_artifact,
    resolve_artifact_path,
)
from polyweather.models.baseline import EmpiricalResidualModel, NoResidualsError, fit_residuals
from polyweather.models.calibrate import blend_logit_ladders
from polyweather.models.calibration_artifacts import (
    CalibrationArtifact,
    apply_calibration,
    load_calibration_artifact,
)
from polyweather.models.ensemble import combine_probability_bounds
from polyweather.models.ensemble_artifacts import (
    ENSEMBLE_MODEL_FAMILY,
    EnsembleArtifact,
    load_ensemble_artifact,
)
from polyweather.models.nowcast import nowcast_anchor
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _lead_for(target: date, today: date, explicit: int | None) -> int | None:
    if explicit is not None:
        return explicit if target - timedelta(days=explicit) < today else None
    minimum = max(1, (target - today).days + 1)
    return minimum if minimum <= 7 else None


def _parse_as_of(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("--as-of must include a timezone")
    return parsed.astimezone(UTC)


def _parse_sources(value: str) -> tuple[str, ...]:
    sources = tuple(item.strip() for item in value.split(",") if item.strip())
    if not sources:
        raise argparse.ArgumentTypeError("--nowcast-sources needs at least one source")
    return sources


def _market_price_ladder(
    store: PostgresStore,
    catalog: Any,
    *,
    as_of: datetime,
    max_age_seconds: float,
) -> tuple[dict[str, float] | None, str]:
    """Build the benchmark-compatible normalized last-price ladder.

    Every bracket must have a YES-token price observed at or before ``as_of``;
    the ladder is rejected if any price is missing, stale, non-positive, or if
    the raw sum exceeds the benchmark's 1.20 guard.
    """
    raw: dict[str, Decimal] = {}
    for item in catalog.markets:
        token = item.yes_token
        if not token:
            return None, "missing_token"
        point = store.latest_price(token, as_of=as_of)
        if point is None:
            return None, "missing_price"
        observed_at, price = point
        age_seconds = (as_of - observed_at).total_seconds()
        if age_seconds > max_age_seconds:
            return None, "stale_price"
        if price <= 0:
            return None, "non_positive"
        raw[item.bracket.label] = Decimal(price)
    if not raw or len(raw) != len(catalog.markets):
        return None, "incomplete_ladder"
    total = sum(raw.values(), Decimal(0))
    if total <= 0:
        return None, "zero_sum"
    if total > Decimal("1.20"):
        return None, "sum_too_high"
    return {label: float(price / total) for label, price in raw.items()}, "last_price"


def _market_blend_run_config(
    *,
    weight: float,
    max_age_seconds: float,
    applied_ladders: int,
    skip_reasons: dict[str, int],
) -> dict[str, object]:
    """Summarize the optional production blend for the run config."""
    return {
        "weight": weight,
        "source": "last_price",
        "max_age_seconds": max_age_seconds,
        "applied_ladders": applied_ladders,
        "skipped_ladders": sum(skip_reasons.values()),
        "skip_reasons": dict(sorted(skip_reasons.items())),
    }


def _forecast_c(
    store: PostgresStore,
    *,
    station_id: str,
    model: str,
    target: date,
    statistic: SettlementStatistic,
    lead: int,
) -> Decimal | None:
    row = store.conn.execute(
        """
        SELECT value
        FROM previous_daily_forecasts
        WHERE station_id = %s AND model = %s AND date_local = %s
          AND statistic = %s AND lead_days = %s
        """,
        (station_id, model, target, statistic.value, lead),
    ).fetchone()
    return None if row is None else Decimal(row[0])


def _champion_for(
    store: PostgresStore,
    *,
    lead: int,
    family: str | None,
) -> tuple[str, str, Path, dict[str, object]]:
    rows = store.conn.execute(
        """
        SELECT model_version, model_family, artifact_path, config
        FROM model_versions
        WHERE status = 'champion'
          AND NULLIF(config->>'lead_days', '')::int = %s
          AND (%s::text IS NULL OR model_family = %s)
        ORDER BY model_version
        """,
        (lead, family, family),
    ).fetchall()
    if not rows:
        suffix = f" family={family}" if family else ""
        raise ValueError(f"no champion for lead={lead}{suffix}")
    if len(rows) > 1:
        versions = ", ".join(str(row[0]) for row in rows)
        raise ValueError(
            f"multiple champions for lead={lead}: {versions}; pass --champion-family",
        )
    version, model_family, artifact_path, config = rows[0]
    return str(version), str(model_family), resolve_artifact_path(artifact_path), dict(config)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--model", default="gfs_seamless")
    parser.add_argument("--target", type=date.fromisoformat, default=date.today())
    parser.add_argument("--lead", type=int, default=None)
    parser.add_argument("--min-samples", type=int, default=60)
    parser.add_argument("--confidence", type=float, default=0.95)
    parser.add_argument(
        "--max-book-age-seconds",
        type=int,
        default=900,
        help="book quotes older than this are persisted as stale and generate no edge",
    )
    parser.add_argument("--station", default=None, help="ICAO filter")
    parser.add_argument(
        "--shortlist",
        action="store_true",
        help="restrict to the five initial Phase 1 stations",
    )
    parser.add_argument(
        "--as-of",
        type=_parse_as_of,
        default=None,
        help="point-in-time clock for lead, nowcast and quote freshness (ISO-8601 with timezone)",
    )
    model_artifact_group = parser.add_mutually_exclusive_group()
    model_artifact_group.add_argument(
        "--artifact",
        type=Path,
        default=None,
        help="load a fitted model artifact instead of refitting",
    )
    model_artifact_group.add_argument(
        "--ensemble-artifact",
        type=Path,
        default=None,
        help="load a registered equal-weight ensemble bundle",
    )
    model_artifact_group.add_argument(
        "--nowcast-artifact",
        type=Path,
        default=None,
        help="load a registered METAR nowcast residual artifact",
    )
    model_artifact_group.add_argument(
        "--champion",
        action="store_true",
        help="load the registered champion for this lead (scoped by family)",
    )
    parser.add_argument(
        "--champion-family",
        default=None,
        help="model family for --champion; required when multiple scopes exist",
    )
    parser.add_argument(
        "--calibration-artifact",
        type=Path,
        default=None,
        help="apply a registered probability-calibration layer over the base ladder",
    )
    parser.add_argument(
        "--market-blend-weight",
        type=float,
        default=None,
        help=(
            "blend the calibrated ladder with the normalized last-price "
            "market ladder in logit space (0=model, 1=market; default: off)"
        ),
    )
    parser.add_argument(
        "--market-price-max-age-seconds",
        type=int,
        default=1800,
        help=(
            "reject market-blend prices older than this many seconds "
            "(default: 1800)"
        ),
    )
    parser.add_argument(
        "--ladder-floor",
        type=float,
        default=None,
        help=(
            "epsilon probability floor for an epsilon-floored challenger "
            "artifact: max(count/N, floor) renormalized, no pseudo-count "
            "(default: off, production smoothing path)"
        ),
    )
    parser.add_argument(
        "--nowcast-sources",
        type=_parse_sources,
        default=("aviationweather", "iem_asos"),
        help="observation sources for live nowcast inference (default: aviationweather,iem_asos)",
    )
    parser.add_argument(
        "--persist",
        action="store_true",
        help="append this inference run to prediction_runs/bracket_predictions",
    )
    parser.add_argument(
        "--model-version",
        default=None,
        help="model version; defaults to the artifact version or residual-baseline-v0",
    )
    args = parser.parse_args()

    if args.station and args.shortlist:
        parser.error("--station and --shortlist are mutually exclusive")
    if args.model_version is not None and not args.model_version.strip():
        parser.error("--model-version must be non-empty")
    if args.champion_family is not None and not args.champion:
        parser.error("--champion-family requires --champion")
    if not 0.0 < args.confidence < 1.0:
        parser.error("--confidence must be in (0, 1)")
    if args.max_book_age_seconds < 1:
        parser.error("--max-book-age-seconds must be positive")
    if args.market_blend_weight is not None and not (
        0.0 <= args.market_blend_weight <= 1.0
    ):
        parser.error("--market-blend-weight must be in [0, 1]")
    if args.market_price_max_age_seconds < 1:
        parser.error("--market-price-max-age-seconds must be positive")
    if args.ladder_floor is not None and not 0.0 < args.ladder_floor < 1.0:
        parser.error("--ladder-floor must be in (0, 1)")

    as_of = args.as_of or datetime.now(UTC)
    today = as_of.date()
    lead = _lead_for(args.target, today, args.lead)
    if lead is None:
        print(f"no available lead for target={args.target} today={today}")
        return 1

    requested_version = args.model_version.strip() if args.model_version else None
    with PostgresStore(args.dsn) as store:
        if args.champion:
            try:
                version, family, path, config = _champion_for(
                    store,
                    lead=lead,
                    family=args.champion_family,
                )
            except ValueError as exc:
                print(f"champion unavailable: {exc}")
                return 1
            if requested_version is not None and requested_version != version:
                print(
                    f"champion model_version={version!r} does not match "
                    f"--model-version={requested_version!r}",
                )
                return 1
            requested_version = version
            if family == ENSEMBLE_MODEL_FAMILY:
                args.ensemble_artifact = path
            elif family == NOWCAST_MODEL_FAMILY:
                args.nowcast_artifact = path
                args.model = str(config.get("base_model") or config.get("model") or args.model)
            elif family == MODEL_FAMILY:
                args.artifact = path
                args.model = str(config.get("model") or args.model)
            else:
                print(f"champion family={family!r} is not supported by inference")
                return 1
        if args.ladder_floor is not None and args.nowcast_artifact is None:
            print(
                "--ladder-floor requires an epsilon-floored challenger "
                "artifact (--nowcast-artifact)",
            )
            return 1
        artifact_sha256: str | None = None
        ensemble: EnsembleArtifact | None = None
        nowcast_artifact: ModelArtifact | None = None
        nowcast_cutoff_hour: int | None = None
        nowcast_late_high_hour: int | None = None
        nowcast_model: str | None = None
        model_family = MODEL_FAMILY
        if args.nowcast_artifact:
            try:
                nowcast_artifact = load_model_artifact(
                    args.nowcast_artifact,
                    allowed_families=(
                        NOWCAST_MODEL_FAMILY,
                        NOWCAST_FLOOR_MODEL_FAMILY,
                    ),
                )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"invalid nowcast artifact {args.nowcast_artifact}: {exc}")
                return 1
            nowcast_config = nowcast_artifact.config
            if nowcast_config.get("mode") != "nowcast":
                print(f"artifact mode={nowcast_config.get('mode')!r} is not nowcast")
                return 1
            artifact_floor = nowcast_config.get("ladder_floor")
            if args.ladder_floor is None and artifact_floor is not None:
                print(
                    f"nowcast model_version={nowcast_artifact.model_version!r} is "
                    f"the epsilon-floored challenger; pass --ladder-floor "
                    f"{float(artifact_floor):g}",
                )
                return 1
            if args.ladder_floor is not None:
                if artifact_floor is None:
                    print(
                        "--ladder-floor requires an epsilon-floored challenger "
                        f"artifact; got model_version={nowcast_artifact.model_version!r}",
                    )
                    return 1
                if float(artifact_floor) != args.ladder_floor:
                    print(
                        f"artifact ladder_floor={float(artifact_floor):g} does not "
                        f"match --ladder-floor={args.ladder_floor:g}",
                    )
                    return 1
            base_model = str(
                nowcast_config.get("base_model") or nowcast_config.get("model") or "",
            )
            if base_model != args.model:
                print(
                    f"nowcast base_model={base_model!r} does not match --model={args.model!r}",
                )
                return 1
            try:
                nowcast_cutoff_hour = int(nowcast_config["cutoff_hour"])
                nowcast_late_high_hour = int(
                    nowcast_config.get("late_high_hour", nowcast_cutoff_hour),
                )
                artifact_lead = int(nowcast_config.get("lead_days", 0))
                artifact_min_samples = int(
                    nowcast_config.get("min_samples", args.min_samples),
                )
            except (KeyError, TypeError, ValueError):
                print("nowcast artifact has invalid cutoff_hour/late_high_hour/lead_days")
                return 1
            if not 0 <= nowcast_cutoff_hour <= 23:
                print(f"nowcast cutoff_hour={nowcast_cutoff_hour} is outside 0..23")
                return 1
            if not 0 <= nowcast_late_high_hour <= 23:
                print(f"nowcast late_high_hour={nowcast_late_high_hour} is outside 0..23")
                return 1
            nowcast_model = str(
                nowcast_config.get("nowcast_model") or f"nowcast@{nowcast_cutoff_hour}",
            )
            if artifact_lead != lead:
                print(
                    f"nowcast lead={artifact_lead} does not match inference lead={lead}",
                )
                return 1
            if nowcast_artifact.data_cutoff >= args.target:
                print(
                    f"nowcast data_cutoff={nowcast_artifact.data_cutoff} "
                    f"is not before target={args.target}",
                )
                return 1
            if (
                requested_version is not None
                and requested_version != nowcast_artifact.model_version
            ):
                print(
                    f"nowcast model_version={nowcast_artifact.model_version!r} "
                    f"does not match --model-version={requested_version!r}",
                )
                return 1
            registered_sha256 = store.model_version_sha256(nowcast_artifact.model_version)
            if registered_sha256 is None:
                print(
                    f"nowcast model_version={nowcast_artifact.model_version!r} is not registered",
                )
                return 1
            if registered_sha256 != nowcast_artifact.sha256:
                print(
                    f"nowcast sha256={nowcast_artifact.sha256} does not match registry "
                    f"sha256={registered_sha256}",
                )
                return 1
            predictors = [
                (
                    base_model,
                    nowcast_artifact.model,
                    nowcast_artifact.sha256,
                    nowcast_artifact.model_version,
                ),
            ]
            model_family = nowcast_artifact.model_family
            model_label = nowcast_model
            model_version = nowcast_artifact.model_version
            data_cutoff = nowcast_artifact.data_cutoff
            min_samples = artifact_min_samples
            train_count = nowcast_artifact.n_samples
            artifact_sha256 = nowcast_artifact.sha256
        elif args.ensemble_artifact:
            try:
                ensemble = load_ensemble_artifact(args.ensemble_artifact)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"invalid ensemble artifact {args.ensemble_artifact}: {exc}")
                return 1
            if requested_version is not None and requested_version != ensemble.model_version:
                print(
                    f"ensemble model_version={ensemble.model_version!r} "
                    f"does not match --model-version={requested_version!r}",
                )
                return 1
            registered_sha256 = store.model_version_sha256(ensemble.model_version)
            if registered_sha256 is None:
                print(
                    f"ensemble model_version={ensemble.model_version!r} is not registered",
                )
                return 1
            if registered_sha256 != ensemble.sha256:
                print(
                    f"ensemble sha256={ensemble.sha256} does not match registry "
                    f"sha256={registered_sha256}",
                )
                return 1
            if ensemble.lead_days != lead:
                print(
                    f"ensemble lead={ensemble.lead_days} does not match inference lead={lead}",
                )
                return 1
            if ensemble.data_cutoff >= args.target:
                print(
                    f"ensemble data_cutoff={ensemble.data_cutoff} is not before "
                    f"target={args.target}",
                )
                return 1
            predictors: list[tuple[str, EmpiricalResidualModel, str | None, str | None]] = []
            for component in ensemble.components:
                component_sha = store.model_version_sha256(component.artifact.model_version)
                if component_sha is None:
                    print(
                        f"component model_version={component.artifact.model_version!r} "
                        "is not registered",
                    )
                    return 1
                if component_sha != component.artifact.sha256:
                    print(
                        f"component model_version={component.artifact.model_version!r} "
                        "registry sha256 mismatch",
                    )
                    return 1
                predictors.append(
                    (
                        component.model,
                        component.artifact.model,
                        component.artifact.sha256,
                        component.artifact.model_version,
                    ),
                )
            model_family = ENSEMBLE_MODEL_FAMILY
            model_label = "ensemble"
            model_version = ensemble.model_version
            data_cutoff = ensemble.data_cutoff
            min_samples = min(
                int(component.artifact.config.get("min_samples", 1))
                for component in ensemble.components
            )
            train_count = ensemble.n_samples
            artifact_sha256 = ensemble.sha256
        elif args.artifact:
            try:
                artifact = load_model_artifact(args.artifact)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"invalid artifact {args.artifact}: {exc}")
                return 1
            artifact_config = artifact.config
            if artifact_config.get("model") != args.model:
                print(
                    f"artifact model={artifact_config.get('model')!r} "
                    f"does not match --model={args.model!r}",
                )
                return 1
            try:
                artifact_lead = int(artifact_config.get("lead_days", 0))
                artifact_min_samples = int(
                    artifact_config.get("min_samples", args.min_samples),
                )
            except (TypeError, ValueError):
                print("artifact has invalid lead_days/min_samples")
                return 1
            if artifact_lead != lead:
                print(f"artifact lead={artifact_lead} does not match inference lead={lead}")
                return 1
            if artifact.data_cutoff >= args.target:
                print(
                    f"artifact data_cutoff={artifact.data_cutoff} is not before "
                    f"target={args.target}",
                )
                return 1
            if requested_version is not None and requested_version != artifact.model_version:
                print(
                    f"artifact model_version={artifact.model_version!r} "
                    f"does not match --model-version={requested_version!r}",
                )
                return 1
            registered_sha256 = store.model_version_sha256(artifact.model_version)
            if registered_sha256 is None:
                print(f"artifact model_version={artifact.model_version!r} is not registered")
                return 1
            if registered_sha256 != artifact.sha256:
                print(
                    f"artifact sha256={artifact.sha256} does not match registry "
                    f"sha256={registered_sha256}",
                )
                return 1
            model_label = args.model
            model_version = artifact.model_version
            data_cutoff = artifact.data_cutoff
            min_samples = artifact_min_samples
            train_count = artifact.n_samples
            artifact_sha256 = artifact.sha256
            predictors = [
                (
                    args.model,
                    artifact.model,
                    artifact.sha256,
                    artifact.model_version,
                ),
            ]
        else:
            samples = list(
                store.training_samples(
                    model=args.model,
                    lead_days=lead,
                    end=args.target - timedelta(days=1),
                )
            )
            if not samples:
                print(f"no training samples for model={args.model} lead={lead}")
                return 1
            fitted_model = fit_residuals(samples, min_samples=args.min_samples)
            model_label = args.model
            data_cutoff = max(sample.date_local for sample in samples)
            min_samples = args.min_samples
            train_count = len(samples)
            model_version = requested_version or "residual-baseline-v0"
            predictors = [(args.model, fitted_model, None, model_version)]
        calibration: CalibrationArtifact | None = None
        calibration_sha256: str | None = None
        calibration_kinds: frozenset[str] | None = None
        calibration_shrinkage = 1.0
        base_model_version = model_version
        if args.calibration_artifact is not None:
            try:
                calibration = load_calibration_artifact(args.calibration_artifact)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"invalid calibration artifact {args.calibration_artifact}: {exc}")
                return 1
            calibration_family = calibration.config.get("base_model_family")
            if calibration_family != model_family:
                print(
                    f"calibration base_model_family={calibration_family!r} "
                    f"does not match inference family={model_family!r}",
                )
                return 1
            try:
                calibration_lead = int(calibration.config["lead_days"])
            except (KeyError, TypeError, ValueError):
                print("calibration artifact has invalid lead_days")
                return 1
            if calibration_lead != lead:
                print(
                    f"calibration lead={calibration_lead} does not match "
                    f"inference lead={lead}",
                )
                return 1
            artifact_models = calibration.config.get("base_models")
            if artifact_models is not None:
                try:
                    fitted_models = tuple(sorted(str(model) for model in artifact_models))
                except TypeError:
                    print("calibration artifact has invalid base_models")
                    return 1
                inference_models = tuple(
                    sorted(str(component_model) for component_model, *_ in predictors)
                )
                if fitted_models != inference_models:
                    print(
                        f"calibration base_models={fitted_models} do not match "
                        f"inference components={inference_models}",
                    )
                    return 1
            raw_kinds = calibration.config.get("kinds")
            if raw_kinds is not None:
                if not isinstance(raw_kinds, list) or not all(
                    isinstance(kind, str) for kind in raw_kinds
                ):
                    print("calibration artifact has invalid kinds")
                    return 1
                calibration_kinds = frozenset(raw_kinds)
                invalid_kinds = calibration_kinds - {"highest", "lowest"}
                if invalid_kinds:
                    print(
                        "calibration artifact has unsupported kinds="
                        f"{sorted(invalid_kinds)}",
                    )
                    return 1
            raw_shrinkage = calibration.config.get("shrinkage", 1.0)
            try:
                calibration_shrinkage = float(raw_shrinkage)
            except (TypeError, ValueError):
                print("calibration artifact has invalid shrinkage")
                return 1
            if not 0.0 <= calibration_shrinkage <= 1.0:
                print("calibration artifact shrinkage must be in [0, 1]")
                return 1
            if (
                calibration.config.get("bracket_source") == "market_catalog"
                and calibration_kinds is None
            ):
                print(
                    "market calibration artifact has no kinds; refusing to apply "
                    "it to unknown statistics",
                )
                return 1
            if calibration.data_cutoff >= args.target:
                print(
                    f"calibration data_cutoff={calibration.data_cutoff} is not "
                    f"before target={args.target}",
                )
                return 1
            registered_sha256 = store.model_version_sha256(calibration.model_version)
            if registered_sha256 is None:
                print(
                    f"calibration model_version={calibration.model_version!r} "
                    "is not registered",
                )
                return 1
            if registered_sha256 != calibration.sha256:
                print(
                    f"calibration sha256={calibration.sha256} does not match "
                    f"registry sha256={registered_sha256}",
                )
                return 1
            calibration_sha256 = calibration.sha256
            model_version = calibration.model_version
            model_label = f"{model_label}+calibration"
            data_cutoff = max(data_cutoff, calibration.data_cutoff)
        model_groups = (
            len(nowcast_artifact.model.groups)
            if nowcast_artifact is not None
            else sum(len(predictor[1].groups) for predictor in predictors)
        )

        persisted_rows: list[BracketPrediction] = []
        market_blend_applied = 0
        market_blend_skips: dict[str, int] = {}

        catalogs = select_preferred_catalogs(
            catalog
            for catalog in build_catalogs(store.latest_events(active=True))
            if catalog.ref.date == args.target
        )
        if args.station:
            catalogs = [
                catalog for catalog in catalogs if catalog.station.icao == args.station.upper()
            ]
        elif args.shortlist:
            shortlist = {station.icao for station in initial_stations()}
            catalogs = [catalog for catalog in catalogs if catalog.station.icao in shortlist]

        print(
            f"target={args.target} model={model_label} components={len(predictors)} "
            f"lead={lead} train={train_count} groups={model_groups} "
            f"catalogs={len(catalogs)} confidence={args.confidence} "
            f"model_version={model_version}"
            + (f" artifact_sha256={artifact_sha256}" if artifact_sha256 else "")
            + (
                f" calibration_sha256={calibration_sha256}"
                if calibration_sha256
                else ""
            )
            + (
                f" calibration_kinds={sorted(calibration_kinds)}"
                if calibration_kinds is not None
                else ""
            )
            + (
                f" calibration_shrinkage={calibration_shrinkage:.2f}"
                if calibration is not None
                else ""
            )
            + (
                f" ladder_floor={args.ladder_floor:g}"
                if args.ladder_floor is not None
                else ""
            ),
        )
        for catalog in catalogs:
            if catalog.resolution_icao and catalog.resolution_icao != catalog.station.icao:
                print(
                    f"{catalog.station.icao} {catalog.ref.kind}: skip resolution station "
                    f"{catalog.resolution_icao} != {catalog.station.icao}"
                )
                continue
            statistic = SettlementStatistic(catalog.ref.kind)
            if (
                calibration_kinds is not None
                and statistic.value not in calibration_kinds
            ):
                print(
                    f"{catalog.station.icao} {statistic.value}: skip calibration "
                    f"kinds={sorted(calibration_kinds)}"
                )
                continue
            component_estimates: list[dict[str, tuple[float, float, float]]] = []
            component_forecasts: list[tuple[str, Decimal]] = []
            component_features: list[dict[str, str | int | None]] = []
            missing_component: str | None = None
            for component_model, component_artifact, component_sha, component_version in predictors:
                forecast = _forecast_c(
                    store,
                    station_id=catalog.station.station_id,
                    model=component_model,
                    target=args.target,
                    statistic=statistic,
                    lead=lead,
                )
                if forecast is None:
                    missing_component = f"{component_model}: no forecast for lead={lead}"
                    break
                component_forecast_f = forecast * Decimal(9) / Decimal(5) + Decimal(32)
                lookup_model = component_model
                lookup_lead = lead
                extra_features: dict[str, str | int | None] = {}
                if nowcast_artifact is not None:
                    assert nowcast_cutoff_hour is not None
                    assert nowcast_late_high_hour is not None
                    assert nowcast_model is not None
                    cutoff_utc = local_cutoff_utc(
                        args.target,
                        nowcast_cutoff_hour,
                        catalog.station.timezone,
                    )
                    if as_of < cutoff_utc:
                        missing_component = (
                            f"{component_model}: nowcast cutoff "
                            f"{nowcast_cutoff_hour}:00 local not reached at {as_of.isoformat()}"
                        )
                        break
                    observed = observed_so_far_f(
                        store,
                        catalog.station,
                        args.target,
                        statistic,
                        nowcast_cutoff_hour,
                        sources=args.nowcast_sources,
                    )
                    if observed is None:
                        missing_component = (
                            f"{component_model}: no METAR observations before cutoff "
                            f"{nowcast_cutoff_hour}:00 local"
                        )
                        break
                    component_forecast_f = nowcast_anchor(
                        statistic,
                        observed_f=observed,
                        forecast_f=component_forecast_f,
                        cutoff_hour=nowcast_cutoff_hour,
                        late_high_hour=nowcast_late_high_hour,
                    )
                    lookup_model = nowcast_model
                    lookup_lead = nowcast_cutoff_hour
                    extra_features = {
                        "base_forecast_f": str(forecast * Decimal(9) / Decimal(5) + Decimal(32)),
                        "observed_so_far_f": str(observed),
                        "anchor_f": str(component_forecast_f),
                        "cutoff_hour": nowcast_cutoff_hour,
                        "observation_sources": ",".join(args.nowcast_sources),
                    }
                try:
                    estimates = component_artifact.bracket_probabilities_with_bounds(
                        station_id=catalog.station.station_id,
                        statistic=statistic,
                        model=lookup_model,
                        lead_days=lookup_lead,
                        month=args.target.month,
                        forecast_f=component_forecast_f,
                        brackets=catalog.brackets,
                        confidence=args.confidence,
                        ladder_floor=args.ladder_floor,
                    )
                except NoResidualsError as exc:
                    missing_component = f"{lookup_model}: {exc}"
                    break
                except ValueError as exc:
                    # Only --ladder-floor reaches this; a floor above
                    # 1/brackets is rejected per ladder.
                    missing_component = str(exc)
                    break
                if not estimates:
                    missing_component = f"{lookup_model}: empty probability ladder"
                    break
                component_estimates.append(estimates)
                component_forecasts.append((component_model, component_forecast_f))
                component_features.append(
                    {
                        "model": component_model,
                        "model_version": component_version,
                        "artifact_sha256": component_sha,
                        "data_cutoff": data_cutoff.isoformat(),
                        "lead_days": lead,
                        "residual_lead_days": lookup_lead,
                        "forecast_c": str(forecast),
                        "forecast_f": str(component_forecast_f),
                        **extra_features,
                    },
                )
            if missing_component is not None:
                print(f"{catalog.station.icao} {statistic.value}: {missing_component}")
                continue
            if ensemble is not None:
                probabilities = combine_probability_bounds(component_estimates)
                forecast_f = sum(
                    (component_forecast for _, component_forecast in component_forecasts),
                    Decimal(0),
                ) / Decimal(len(component_forecasts))
            else:
                probabilities = component_estimates[0]
                forecast_f = component_forecasts[0][1]
            if calibration is not None:
                probabilities = apply_calibration(
                    probabilities,
                    calibration.calibrator,
                    shrinkage=calibration_shrinkage,
                )
            market_blend_info: dict[str, object] | None = None
            market_blend_status = "off"
            if args.market_blend_weight is not None:
                market_ladder, reason = _market_price_ladder(
                    store,
                    catalog,
                    as_of=as_of,
                    max_age_seconds=args.market_price_max_age_seconds,
                )
                if market_ladder is None:
                    market_blend_status = f"skip:{reason}"
                else:
                    blended = blend_logit_ladders(
                        {label: value[0] for label, value in probabilities.items()},
                        market_ladder,
                        market_weight=args.market_blend_weight,
                    )
                    if blended is None:
                        market_blend_status = "skip:label_mismatch"
                    else:
                        for label, (_point, lower, upper) in probabilities.items():
                            blended_point = blended[label]
                            probabilities[label] = (
                                blended_point,
                                min(lower, blended_point),
                                max(upper, blended_point),
                            )
                        market_blend_info = {
                            "weight": args.market_blend_weight,
                            "source": "last_price",
                            "brackets": len(market_ladder),
                        }
                        market_blend_status = (
                            f"last_price weight={args.market_blend_weight:.2f}"
                        )
                if market_blend_info is not None:
                    market_blend_applied += 1
                else:
                    reason = market_blend_status.removeprefix("skip:")
                    market_blend_skips[reason] = (
                        market_blend_skips.get(reason, 0) + 1
                    )
            features = {
                "model": model_label,
                "model_version": model_version,
                "target_date": args.target.isoformat(),
                "lead_days": lead,
                "month": args.target.month,
                "station_id": catalog.station.station_id,
                "statistic": statistic.value,
                "forecast_f": str(forecast_f),
                "min_samples": min_samples,
                "confidence": args.confidence,
                "data_cutoff": data_cutoff.isoformat(),
                "artifact_sha256": artifact_sha256,
                "brackets": [
                    {
                        "label": item.bracket.label,
                        "kind": item.bracket.kind.value,
                        "low": None if item.bracket.low is None else str(item.bracket.low),
                        "high": None if item.bracket.high is None else str(item.bracket.high),
                        "unit": item.bracket.unit.value,
                    }
                    for item in catalog.markets
                ],
                "rule_hashes": sorted(item.spec.rule_hash for item in catalog.markets),
            }
            if args.ladder_floor is not None:
                features["ladder_floor"] = args.ladder_floor
            if ensemble is not None:
                features["components"] = component_features
            if market_blend_info is not None:
                features["market_blend"] = market_blend_info
            if nowcast_artifact is not None:
                features["nowcast"] = component_features[0]
                features["observation_sources"] = list(args.nowcast_sources)
            if calibration is not None:
                features["calibration"] = {
                    "model_version": calibration.model_version,
                    "base_model_version": base_model_version,
                    "artifact_sha256": calibration_sha256,
                    "method": calibration.method,
                    "shrinkage": calibration_shrinkage,
                    "data_cutoff": calibration.data_cutoff.isoformat(),
                    "kinds": (
                        sorted(calibration_kinds)
                        if calibration_kinds is not None
                        else None
                    ),
                }
            features_hash = payload_hash(features)

            gamma_prices = [
                float(item.market.outcome_prices[0])
                for item in catalog.markets
                if item.market.outcome_prices
            ]
            gamma_total = sum(gamma_prices)
            gamma_reliable = (
                args.as_of is None
                and len(gamma_prices) == len(catalog.markets)
                and abs(gamma_total - 1.0) <= 0.25
            )
            print(
                f"\n{catalog.station.icao} {statistic.value} "
                f"lead={lead} forecast={forecast_f:.1f}F "
                f"gamma_sum={gamma_total:.2f} market_blend={market_blend_status} "
                f"errors={list(catalog.errors)}",
            )
            for item in catalog.markets:
                estimate = probabilities.get(item.bracket.label)
                if estimate is None:
                    continue
                probability, probability_lcb, probability_ucb = estimate
                price: float | None = None
                price_source: str | None = None
                price_observed_at: datetime | None = None
                price_age_seconds: float | None = None
                if item.yes_token:
                    quote = store.latest_book_quote(item.yes_token, as_of=as_of)
                    if quote is not None and quote[0] is not None and quote[1] is not None:
                        price = float((quote[0] + quote[1]) / Decimal(2))
                        price_observed_at = quote[2]
                        quote_checked_at = as_of
                        price_age_seconds = (quote_checked_at - price_observed_at).total_seconds()
                        if book_quote_is_stale(
                            observed_at=price_observed_at,
                            now=quote_checked_at,
                            max_age_seconds=args.max_book_age_seconds,
                        ):
                            price_source = "book_stale"
                        else:
                            price_source = "book"
                if price is None and gamma_reliable and item.market.outcome_prices:
                    price = float(item.market.outcome_prices[0])
                    price_source = "gamma"
                    price_observed_at = None
                edge: float | None = None
                edge_lcb: float | None = None
                if price is not None and price_source == "book":
                    edge = probability - price
                    edge_lcb = probability_lcb - price
                    print(
                        f"  {item.bracket.label:>14}  p={probability:.3f} "
                        f"lcb={probability_lcb:.3f} ucb={probability_ucb:.3f}  "
                        f"px={price:.3f} ({price_source})  "
                        f"edge={edge:+.3f} edge_lcb={edge_lcb:+.3f}",
                    )
                elif price_source == "book_stale":
                    shown_age = max(0.0, price_age_seconds or 0.0)
                    print(
                        f"  {item.bracket.label:>14}  p={probability:.3f} "
                        f"lcb={probability_lcb:.3f} ucb={probability_ucb:.3f}  "
                        f"px={price:.3f} (book_stale age={shown_age:.0f}s)  no edge",
                    )
                elif price_source == "gamma":
                    print(
                        f"  {item.bracket.label:>14}  p={probability:.3f} "
                        f"lcb={probability_lcb:.3f} ucb={probability_ucb:.3f}  "
                        f"px={price:.3f} (gamma, no timestamp)  no edge",
                    )
                else:
                    print(
                        f"  {item.bracket.label:>14}  p={probability:.3f} "
                        f"lcb={probability_lcb:.3f} ucb={probability_ucb:.3f}",
                    )
                if args.persist:
                    persisted_rows.append(
                        BracketPrediction(
                            station_id=catalog.station.station_id,
                            statistic=statistic,
                            event_id=catalog.event.event_id,
                            event_slug=catalog.event.slug,
                            market_id=item.market.market_id or item.market.slug or "",
                            condition_id=item.market.condition_id,
                            yes_token=item.yes_token,
                            bracket=item.bracket,
                            forecast_f=forecast_f,
                            probability=probability,
                            probability_lcb=probability_lcb,
                            probability_ucb=probability_ucb,
                            market_price=price,
                            market_price_source=price_source,
                            market_price_observed_at=price_observed_at,
                            edge=edge,
                            edge_lcb=edge_lcb,
                            features_hash=features_hash,
                        ),
                    )

        if args.persist:
            if not persisted_rows:
                print("persist: no bracket predictions to write")
            else:
                config = {
                    "model": model_label,
                    "model_version": model_version,
                    "model_family": model_family,
                    "target_date": args.target.isoformat(),
                    "lead_days": lead,
                    "min_samples": min_samples,
                    "confidence": args.confidence,
                    "max_book_age_seconds": args.max_book_age_seconds,
                    "data_cutoff": data_cutoff.isoformat(),
                    "artifact_sha256": artifact_sha256,
                    "as_of": as_of.isoformat(),
                    "station_filter": args.station.upper() if args.station else None,
                    "shortlist": args.shortlist,
                    "forecast_table": "previous_daily_forecasts",
                    "label_table": "settlement_labels",
                }
                if calibration is not None:
                    config.update(
                        {
                            "base_model_version": base_model_version,
                            "calibration": {
                                "model_version": calibration.model_version,
                                "model_family": calibration.model_family,
                                "artifact_sha256": calibration_sha256,
                                "method": calibration.method,
                                "shrinkage": calibration_shrinkage,
                                "data_cutoff": calibration.data_cutoff.isoformat(),
                                "kinds": (
                                    sorted(calibration_kinds)
                                    if calibration_kinds is not None
                                    else None
                                ),
                            },
                        },
                    )
                if args.ladder_floor is not None:
                    config["ladder_floor"] = args.ladder_floor
                if args.market_blend_weight is not None:
                    config["market_blend"] = _market_blend_run_config(
                        weight=args.market_blend_weight,
                        max_age_seconds=args.market_price_max_age_seconds,
                        applied_ladders=market_blend_applied,
                        skip_reasons=market_blend_skips,
                    )
                if nowcast_artifact is not None:
                    config.update(
                        {
                            "mode": "nowcast",
                            "base_model": args.model,
                            "cutoff_hour": nowcast_cutoff_hour,
                            "late_high_hour": nowcast_late_high_hour,
                            "observation_sources": list(args.nowcast_sources),
                            "nowcast_model": nowcast_model,
                        },
                    )
                if ensemble is not None:
                    config.update(
                        {
                            "ensemble": "equal_weight",
                            "probability_lcb": "min_components",
                            "components": [
                                {
                                    "model": component_model,
                                    "model_version": component_version,
                                    "artifact_sha256": component_sha,
                                }
                                for (
                                    component_model,
                                    _,
                                    component_sha,
                                    component_version,
                                ) in predictors
                            ],
                        },
                    )
                prediction_run = PredictionRun(
                    as_of=as_of,
                    data_cutoff=data_cutoff,
                    target_date=args.target,
                    model=model_label,
                    model_version=model_version,
                    lead_days=lead,
                    min_samples=min_samples,
                    confidence=args.confidence,
                    config_hash=payload_hash(config),
                    config=config,
                )
                run_id = store.record_prediction_run(prediction_run, persisted_rows)
                store.commit()
                print(
                    f"persisted run_id={run_id} rows={len(persisted_rows)} "
                    f"model_version={prediction_run.model_version}",
                )

    if args.persist and not persisted_rows:
        print("no predictions persisted; refusing to report success")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
