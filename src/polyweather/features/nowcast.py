"""Point-in-time features built from the current local day's METARs."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from polyweather.domain.labels import label_from_reports
from polyweather.domain.models import SettlementStatistic, Unit
from polyweather.domain.settlement import temperature_for_unit
from polyweather.domain.stations import StationSpec
from polyweather.storage.postgres import PostgresStore


def local_cutoff_utc(target_date: date, cutoff_hour: int, timezone: str) -> datetime:
    """Return the UTC instant of a local clock hour on ``target_date``."""
    if not 0 <= cutoff_hour <= 23:
        raise ValueError("cutoff_hour must be in 0..23")
    tz = ZoneInfo(timezone)
    return datetime.combine(
        target_date,
        time(hour=cutoff_hour),
        tzinfo=tz,
    ).astimezone(UTC)


def observed_so_far_f(
    store: PostgresStore,
    station: StationSpec,
    target_date: date,
    statistic: SettlementStatistic,
    cutoff_hour: int,
    *,
    sources: Iterable[str] = ("iem_asos",),
) -> Decimal | None:
    """Settlement statistic over METARs strictly before the local cutoff hour.

    Returns ``None`` when there are no routine temperatures yet. The report's
    observation timestamp is used as its availability time; the archive does
    not retain the original publication timestamp.

    ``sources`` is explicit: training uses the IEM archive, while live
    inference can pass both the AWC collector and IEM. Exact duplicate rows
    (same observation timestamp and raw report) are collapsed because the
    storage primary key does not include ``source``.
    """
    source_list = tuple(dict.fromkeys(source for source in sources if source))
    if not source_list:
        raise ValueError("at least one observation source is required")
    tz = ZoneInfo(station.timezone)
    start = datetime.combine(target_date, time.min, tzinfo=tz).astimezone(UTC)
    end = local_cutoff_utc(target_date, cutoff_hour, station.timezone)
    merged = []
    for source in source_list:
        merged.extend(
            store.metar_observations(
                station.icao,
                start=start,
                end=end,
                source=source,
            ),
        )
    # Enforce the point-in-time window in the feature layer as well as in the
    # query. A store or cache that returns a later report must never leak the
    # settlement outcome into the nowcast.
    reports = tuple(
        {
            (observation.observed_at_utc, observation.raw): observation
            for observation in merged
            if start <= observation.observed_at_utc < end
        }.values(),
    )
    if not reports:
        return None
    try:
        label = label_from_reports(
            station,
            target_date,
            statistic,
            reports,
            input_source="+".join(source_list),
        )
    except ValueError:
        return None
    if station.unit is Unit.F:
        return label.value
    return temperature_for_unit(label.value, Unit.F)
