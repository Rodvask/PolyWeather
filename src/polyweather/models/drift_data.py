"""Shared loading of previous-forecast residuals for drift tooling."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from polyweather.domain.models import Unit
from polyweather.domain.settlement import temperature_for_unit
from polyweather.domain.stations import initial_stations
from polyweather.features.nowcast import observed_so_far_f
from polyweather.models.drift import ResidualPoint
from polyweather.models.nowcast import nowcast_anchor

if TYPE_CHECKING:
    from polyweather.storage.postgres import PostgresStore

UNIT_MAP = {
    "C": Unit.C,
    "°C": Unit.C,
    "F": Unit.F,
    "°F": Unit.F,
}


def to_f(value: Decimal, unit: str) -> float | None:
    parsed = UNIT_MAP.get(str(unit).strip().upper())
    if parsed is None:
        return None
    return float(temperature_for_unit(value, Unit.F) if parsed is Unit.C else value)


def load_residual_points(
    store: PostgresStore,
    *,
    start: date,
    end: date,
    stations: list[str],
    models: list[str],
    leads: set[int],
    label_as_of: datetime | None = None,
) -> tuple[dict[tuple[str, str, int, str], list[ResidualPoint]], int]:
    """Load joined previous forecasts/labels and convert errors to °F.

    ``label_as_of`` restricts settlement labels to rows computed by that
    timestamp, which is required for point-in-time backtests.
    """
    if label_as_of is not None and label_as_of.tzinfo is None:
        raise ValueError("label_as_of must be timezone-aware")
    label_filter = ""
    if label_as_of is not None:
        label_filter = "AND computed_at <= %s"
    rows = store.conn.execute(
        f"""
        WITH latest_labels AS (
            SELECT DISTINCT ON (station_id, date_local, statistic)
                station_id, date_local, statistic, value, unit
            FROM settlement_labels
            WHERE source IN ('nws_cli', 'metar_routine')
              {label_filter}
            ORDER BY station_id, date_local, statistic,
                     CASE source WHEN 'nws_cli' THEN 0 ELSE 1 END,
                     computed_at DESC, revision DESC, label_id DESC
        )
        SELECT f.station_id, f.model, f.lead_days, f.statistic, f.date_local,
               f.value, f.unit, l.value, l.unit
        FROM previous_daily_forecasts f
        JOIN latest_labels l
          ON l.station_id = f.station_id
         AND l.date_local = f.date_local
         AND l.statistic = f.statistic
        WHERE f.source = 'open_meteo_previous_runs'
          AND f.date_local >= %s AND f.date_local <= %s
          AND (%s::text[] = '{{}}'::text[] OR f.station_id = ANY(%s))
          AND (%s::text[] = '{{}}'::text[] OR f.model = ANY(%s))
          AND (%s::smallint[] = '{{}}'::smallint[] OR f.lead_days = ANY(%s))
        ORDER BY f.station_id, f.model, f.lead_days, f.statistic, f.date_local
        """,
        tuple(
            ([label_as_of] if label_as_of is not None else [])
            + [
                start,
                end,
                stations,
                stations,
                models,
                models,
                sorted(leads),
                sorted(leads),
            ]
        ),
    ).fetchall()
    grouped: dict[tuple[str, str, int, str], list[ResidualPoint]] = defaultdict(list)
    skipped_unit = 0
    for (
        station_id,
        model,
        lead_days,
        statistic,
        date_local,
        forecast_value,
        forecast_unit,
        label_value,
        label_unit,
    ) in rows:
        forecast_f = to_f(forecast_value, forecast_unit)
        observed_f = to_f(label_value, label_unit)
        if forecast_f is None or observed_f is None:
            skipped_unit += 1
            continue
        grouped[(str(station_id), str(model), int(lead_days), str(statistic))].append(
            ResidualPoint(date_local=date_local, error_f=forecast_f - observed_f),
        )
    return grouped, skipped_unit


def load_nowcast_residual_points(
    store: PostgresStore,
    *,
    start: date,
    end: date,
    stations: list[str],
    base_model: str,
    base_lead_days: int,
    cutoff_hour: int,
    late_high_hour: int,
    nowcast_model: str | None = None,
    sources: tuple[str, ...] = ("iem_asos",),
    label_as_of: datetime | None = None,
) -> tuple[dict[tuple[str, str, int, str], list[ResidualPoint]], int]:
    """Reconstruct the production nowcast anchor and its daily residuals.

    The anchor is deterministic (observed extreme versus the archived base
    forecast), so historical residuals can be rebuilt from the same inputs as
    ``build_nowcast_artifact``. The scope key is the inference model name and
    lead (the cutoff hour), which is what ``predict_brackets`` writes for a
    ``nowcast@<cutoff>`` run. Days without observations before the cutoff are
    skipped instead of being treated as zero error.
    """
    if base_lead_days < 1:
        raise ValueError("base_lead_days must be positive")
    if not 0 <= cutoff_hour <= 23:
        raise ValueError("cutoff_hour must be in 0..23")
    if not 0 <= late_high_hour <= 23:
        raise ValueError("late_high_hour must be in 0..23")
    model_name = (nowcast_model or f"nowcast@{cutoff_hour}").strip()
    if not model_name:
        raise ValueError("nowcast_model must be non-empty")
    if label_as_of is not None and label_as_of.tzinfo is None:
        raise ValueError("label_as_of must be timezone-aware")

    samples = store.training_samples(
        model=base_model,
        lead_days=base_lead_days,
        start=start,
        end=end,
        label_as_of=label_as_of,
    )
    station_specs = {station.station_id: station for station in initial_stations()}
    selected = set(stations)
    grouped: dict[tuple[str, str, int, str], list[ResidualPoint]] = defaultdict(list)
    skipped = 0
    for sample in samples:
        if selected and sample.station_id not in selected:
            continue
        station = station_specs.get(sample.station_id)
        if station is None:
            skipped += 1
            continue
        observed = observed_so_far_f(
            store,
            station,
            sample.date_local,
            sample.statistic,
            cutoff_hour,
            sources=sources,
        )
        if observed is None:
            skipped += 1
            continue
        anchor = nowcast_anchor(
            sample.statistic,
            observed_f=observed,
            forecast_f=sample.forecast_f,
            cutoff_hour=cutoff_hour,
            late_high_hour=late_high_hour,
        )
        grouped[
            (sample.station_id, model_name, base_lead_days, sample.statistic.value)
        ].append(
            ResidualPoint(
                date_local=sample.date_local,
                error_f=float(anchor - sample.observed_f),
            ),
        )
    return grouped, skipped
