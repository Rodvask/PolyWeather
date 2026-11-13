#!/usr/bin/env python
"""Report forecast-residual drift and a conservative risk multiplier.

This is an offline/evaluator job: it never sizes or submits orders. It compares
the last ``--recent-days`` of daily forecast residuals with the preceding
``--reference-days`` for each station/model/lead and emits one of:

* ``ok``: multiplier 1.0
* ``warning``: multiplier 0.5
* ``drift``: multiplier 0.0
* ``insufficient``: multiplier 0.0 by default (fail closed); configurable

The consumer decides how to apply the multiplier. The report is deliberately
scope-local: one degraded station/lead does not pause every route. Scope
filters mark the payload ``complete=false``; sizing consumers must reject it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path

from polyweather.models.artifacts import (
    NOWCAST_MODEL_FAMILY,
    load_model_artifact,
)
from polyweather.models.drift import detect_residual_drift
from polyweather.models.drift_data import (
    load_nowcast_residual_points,
    load_residual_points,
)
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _report_hash(payload: dict[str, object]) -> str:
    """Content hash excluding generation time, for idempotent snapshots."""
    content = {key: value for key, value in payload.items() if key != "generated_at"}
    encoded = json.dumps(
        content,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_nowcast_config(
    store: PostgresStore,
    path: Path | None,
    *,
    disabled: bool,
) -> dict[str, object] | None:
    """Resolve the production nowcast artifact and its drift scope config.

    Without an explicit artifact, use the newest registered nowcast version
    (champion first) and read its config from the registry. That keeps the
    scheduled report working when model artifacts are not baked into an image.
    An explicit artifact is validated against its registry SHA-256.
    """
    if disabled:
        return None
    model_version: str
    artifact_sha: str
    data_cutoff: str
    source: str
    artifact_path: str | None = None
    if path is None:
        row = store.conn.execute(
            """
            SELECT model_version, artifact_sha256, config, data_cutoff
            FROM model_versions
            WHERE model_family = %s
            ORDER BY (status = 'champion') DESC, created_at DESC
            LIMIT 1
            """,
            (NOWCAST_MODEL_FAMILY,),
        ).fetchone()
        if row is None:
            return None
        model_version, artifact_sha, config, cutoff_date = row
        data_cutoff = cutoff_date.isoformat()
        source = "registry"
    else:
        try:
            artifact = load_model_artifact(
                path,
                allowed_families=(NOWCAST_MODEL_FAMILY,),
            )
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid nowcast artifact {path}: {exc}") from exc
        model_version = artifact.model_version
        artifact_sha = artifact.sha256
        data_cutoff = artifact.data_cutoff.isoformat()
        config = artifact.config
        artifact_path = str(path)
        source = "artifact"
        registry_sha = store.model_version_sha256(model_version)
        if registry_sha is None:
            raise ValueError(
                f"nowcast model_version {model_version!r} is not registered",
            )
        if registry_sha != artifact_sha:
            raise ValueError(
                f"nowcast artifact sha256={artifact_sha} does not match "
                f"registry sha256={registry_sha}",
            )
    try:
        base_model = str(config.get("base_model") or config.get("model") or "")
        base_lead_days = int(config["lead_days"])
        cutoff_hour = int(config["cutoff_hour"])
        late_high_hour = int(config.get("late_high_hour", cutoff_hour))
        nowcast_model = str(
            config.get("nowcast_model") or f"nowcast@{cutoff_hour}",
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"invalid nowcast config for {model_version!r}: {exc}",
        ) from exc
    if not base_model:
        raise ValueError("nowcast artifact has no base_model")
    if base_lead_days < 1:
        raise ValueError("nowcast artifact lead_days must be positive")
    if not 0 <= cutoff_hour <= 23:
        raise ValueError("nowcast artifact cutoff_hour must be in 0..23")
    if not 0 <= late_high_hour <= 23:
        raise ValueError("nowcast artifact late_high_hour must be in 0..23")
    if not nowcast_model:
        raise ValueError("nowcast artifact has no nowcast_model")
    return {
        "model_version": model_version,
        "source": source,
        "artifact_path": artifact_path,
        "artifact_sha256": artifact_sha,
        "data_cutoff": data_cutoff,
        "base_model": base_model,
        "base_lead_days": base_lead_days,
        "cutoff_hour": cutoff_hour,
        "late_high_hour": late_high_hour,
        "nowcast_model": nowcast_model,
    }


def _csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--start",
        type=date.fromisoformat,
        default=date(2025, 1, 1),
        help="first label date to load (default: 2025-01-01)",
    )
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=None,
        help="last label date to load (default: latest label)",
    )
    parser.add_argument("--recent-days", type=int, default=14)
    parser.add_argument("--reference-days", type=int, default=28)
    parser.add_argument("--min-samples", type=int, default=5)
    parser.add_argument("--warning-mae-ratio", type=float, default=1.25)
    parser.add_argument("--severe-mae-ratio", type=float, default=1.50)
    parser.add_argument("--warning-mae-delta-f", type=float, default=0.75)
    parser.add_argument("--severe-mae-delta-f", type=float, default=1.50)
    parser.add_argument("--warning-bias-worsening-f", type=float, default=3.0)
    parser.add_argument("--severe-bias-worsening-f", type=float, default=6.0)
    parser.add_argument(
        "--insufficient-multiplier",
        type=float,
        default=0.0,
        help="risk multiplier when a scope lacks minimum evidence (default: 0.0)",
    )
    parser.add_argument("--station", default=None, help="comma-separated station ids")
    parser.add_argument("--model", default=None, help="comma-separated forecast models")
    parser.add_argument("--lead", default=None, help="comma-separated lead days")
    parser.add_argument(
        "--nowcast-artifact",
        type=Path,
        default=None,
        help="nowcast model artifact; default: latest registered nowcast artifact",
    )
    parser.add_argument(
        "--no-nowcast",
        action="store_true",
        help="do not add the production nowcast drift scope",
    )
    parser.add_argument(
        "--nowcast-sources",
        default="iem_asos",
        help="comma-separated observation sources for historical nowcast anchors",
    )
    parser.add_argument(
        "--only-degraded",
        action="store_true",
        help="hide ok/insufficient scopes (diagnostic only; report becomes incomplete)",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument(
        "--persist",
        action="store_true",
        help="append the snapshot to drift_reports/drift_scopes",
    )
    args = parser.parse_args()

    if args.start > (args.end or date.max):
        parser.error("--start must be on or before --end")
    if args.recent_days < 1 or args.reference_days < 1:
        parser.error("--recent-days and --reference-days must be positive")
    if args.min_samples < 1:
        parser.error("--min-samples must be positive")
    if not 0.0 < args.warning_mae_ratio < args.severe_mae_ratio:
        parser.error("MAE ratios must satisfy 0 < warning < severe")
    if not 0.0 < args.warning_mae_delta_f < args.severe_mae_delta_f:
        parser.error("MAE deltas must satisfy 0 < warning < severe")
    if not 0.0 < args.warning_bias_worsening_f < args.severe_bias_worsening_f:
        parser.error("bias worsening must satisfy 0 < warning < severe")
    if not 0.0 <= args.insufficient_multiplier <= 1.0:
        parser.error("--insufficient-multiplier must be in [0, 1]")
    stations = _csv(args.station)
    models = _csv(args.model)
    try:
        leads = {int(value) for value in _csv(args.lead)}
    except ValueError:
        parser.error("--lead values must be integers")
    if any(lead < 1 for lead in leads):
        parser.error("--lead values must be positive")
    nowcast_sources = tuple(_csv(args.nowcast_sources))
    if not args.no_nowcast and not nowcast_sources:
        parser.error("--nowcast-sources needs at least one source")

    with PostgresStore(args.dsn) as store:
        latest_label = store.conn.execute(
            "SELECT max(date_local) FROM settlement_labels",
        ).fetchone()[0]
        end = latest_label if args.end is None else args.end
        if end is None:
            print("no settlement labels")
            return 0
        try:
            nowcast = _load_nowcast_config(
                store,
                args.nowcast_artifact,
                disabled=args.no_nowcast,
            )
        except (OSError, TypeError, ValueError) as exc:
            parser.error(f"nowcast: {exc}")
        grouped, skipped_unit = load_residual_points(
            store,
            start=args.start,
            end=end,
            stations=stations,
            models=models,
            leads=leads,
        )
        skipped_nowcast = 0
        if (
            nowcast is not None
            and (not models or str(nowcast["nowcast_model"]) in models)
            and (not leads or int(nowcast["base_lead_days"]) in leads)
        ):
            nowcast_grouped, skipped_nowcast = load_nowcast_residual_points(
                store,
                start=args.start,
                end=end,
                stations=stations,
                base_model=str(nowcast["base_model"]),
                base_lead_days=int(nowcast["base_lead_days"]),
                cutoff_hour=int(nowcast["cutoff_hour"]),
                late_high_hour=int(nowcast["late_high_hour"]),
                nowcast_model=str(nowcast["nowcast_model"]),
                sources=nowcast_sources,
            )
            overlap = set(grouped) & set(nowcast_grouped)
            if overlap:
                raise ValueError(f"duplicate drift scopes: {sorted(overlap)}")
            grouped.update(nowcast_grouped)

    scopes: list[dict[str, object]] = []
    for (station_id, model, lead_days, statistic), points in sorted(grouped.items()):
        result = detect_residual_drift(
            points,
            end_date=end,
            recent_days=args.recent_days,
            reference_days=args.reference_days,
            min_samples=args.min_samples,
            warning_mae_ratio=args.warning_mae_ratio,
            severe_mae_ratio=args.severe_mae_ratio,
            warning_mae_delta_f=args.warning_mae_delta_f,
            severe_mae_delta_f=args.severe_mae_delta_f,
            warning_bias_worsening_f=args.warning_bias_worsening_f,
            severe_bias_worsening_f=args.severe_bias_worsening_f,
            insufficient_multiplier=args.insufficient_multiplier,
        )
        if args.only_degraded and result.status in {"ok", "insufficient"}:
            continue
        scopes.append(
            {
                "station_id": station_id,
                "model": model,
                "lead_days": lead_days,
                "statistic": statistic,
                "status": result.status,
                "risk_multiplier": result.risk_multiplier,
                "reason": result.reason,
                "recent": asdict(result.recent),
                "reference": asdict(result.reference),
                "mae_ratio": result.mae_ratio,
                "mae_delta_f": result.mae_delta_f,
                "bias_shift_f": result.bias_shift_f,
                "bias_worsening_f": result.bias_worsening_f,
            },
        )

    counts = Counter(str(scope["status"]) for scope in scopes)
    summary = {
        "scopes": len(scopes),
        "ok": counts.get("ok", 0),
        "warning": counts.get("warning", 0),
        "drift": counts.get("drift", 0),
        "insufficient": counts.get("insufficient", 0),
        "min_risk_multiplier": min(
            (float(scope["risk_multiplier"]) for scope in scopes),
            default=args.insufficient_multiplier,
        ),
        "skipped_unit": skipped_unit,
        "skipped_nowcast": skipped_nowcast,
    }
    filters = {
        "stations": sorted(stations),
        "models": sorted(models),
        "leads": sorted(leads),
        "only_degraded": args.only_degraded,
    }
    scope_complete = not (
        args.only_degraded or stations or models or leads
    )
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "start": args.start.isoformat(),
        "end": end.isoformat(),
        "complete": scope_complete,
        "filters": filters,
        "windows": {
            "recent_days": args.recent_days,
            "reference_days": args.reference_days,
            "min_samples": args.min_samples,
        },
        "thresholds": {
            "warning_mae_ratio": args.warning_mae_ratio,
            "severe_mae_ratio": args.severe_mae_ratio,
            "warning_mae_delta_f": args.warning_mae_delta_f,
            "severe_mae_delta_f": args.severe_mae_delta_f,
            "warning_bias_worsening_f": args.warning_bias_worsening_f,
            "severe_bias_worsening_f": args.severe_bias_worsening_f,
            "insufficient_multiplier": args.insufficient_multiplier,
        },
        "summary": summary,
        "nowcast": nowcast,
        "scopes": scopes,
    }
    if args.persist:
        report_hash = _report_hash(payload)
        with PostgresStore(args.dsn) as store:
            report_id, inserted = store.record_drift_report(
                payload,
                report_hash=report_hash,
            )
            if args.json_out is not None:
                args.json_out.parent.mkdir(parents=True, exist_ok=True)
                args.json_out.write_text(
                    json.dumps(payload, indent=2),
                    encoding="utf-8",
                )
            if scope_complete:
                store.record_health(
                    "drift_snapshot",
                    last_ts=datetime.now(UTC),
                    status="ok",
                )
            store.commit()
        health_text = "ok" if scope_complete else "skipped_partial"
        print(
            f"persisted report_id={report_id} inserted={str(inserted).lower()} "
            f"health={health_text}",
            file=sys.stderr,
        )
    elif args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"window={args.start}..{end} recent={args.recent_days}d "
            f"reference={args.reference_days}d scopes={summary['scopes']} "
            f"ok={summary['ok']} warning={summary['warning']} "
            f"drift={summary['drift']} insufficient={summary['insufficient']} "
            f"min_multiplier={summary['min_risk_multiplier']:.2f}",
        )
        for scope in scopes:
            print(
                f"  {scope['status']:>12} x{float(scope['risk_multiplier']):.2f} "
                f"{scope['station_id']} {scope['model']} lead={scope['lead_days']} "
                f"{scope['statistic']} {scope['reason']}",
            )
        if skipped_unit:
            print(f"  skipped_unit_rows={skipped_unit}")
        if skipped_nowcast:
            print(f"  skipped_nowcast_rows={skipped_nowcast}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
