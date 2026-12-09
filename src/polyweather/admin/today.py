"""Read-only extras for the Today page.

``context`` adds what the generic event view does not carry: each event's
outlook of the final high, when its ladder closes and its station timezone,
plus every trading station with coordinates for the world map.
``observations`` returns one event's routine temperatures of the target day in
the ladder unit, built exactly as the engine prices them
(:func:`polyweather.engine.model.build_traces`).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.rows import dict_row

from polyweather.domain.models import Unit
from polyweather.domain.stations import get_station_by_id, trading_stations
from polyweather.engine.model import ObservationRow, build_traces

DAY_MINUTES = 24 * 60
OUTLOOK_KEYS = ("p10", "p50", "p90")


def _local_day_bounds(day: date, timezone: str) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=ZoneInfo(timezone))
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def _outlook(raw: Any) -> dict[str, float] | None:
    if not isinstance(raw, dict) or any(raw.get(key) is None for key in OUTLOOK_KEYS):
        return None
    return {key: float(raw[key]) for key in OUTLOOK_KEYS}


def _timezone(station_id: str) -> str:
    station = get_station_by_id(station_id)
    return station.timezone if station else "UTC"


def bracket_bounds(brackets: list[dict[str, Any]]) -> list[float]:
    """Distinct finite bracket edges, ascending."""
    edges = {
        float(value)
        for raw in brackets
        for value in (raw.get("lower"), raw.get("upper"))
        if value is not None
    }
    return sorted(edges)


def observation_series(
    rows: list[ObservationRow], *, timezone: str, unit: Unit, target: date
) -> list[dict[str, int]]:
    """Routine settlement values of the local ``target`` day as ``{minute, value}``."""
    trace = build_traces(rows, timezone, unit).get(target)
    if trace is None:
        return []
    return [
        {"minute": minute, "value": value}
        for minute, value in zip(trace.minutes, trace.values, strict=True)
    ]


def now_minute(now: datetime, *, timezone: str, target: date) -> int | None:
    """Local minute of ``now`` on the target day: ``None`` before it, the full day after."""
    local = now.astimezone(ZoneInfo(timezone))
    if local.date() < target:
        return None
    if local.date() > target:
        return DAY_MINUTES
    return local.hour * 60 + local.minute


class TodayStore:
    def __init__(self, conn: Connection[Any]) -> None:
        self.conn = conn

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.conn.cursor(row_factory=dict_row) as cursor:
            return list(cursor.execute(sql, params).fetchall())

    def context(self, now: datetime) -> dict[str, Any]:
        rows = self._rows(
            "SELECT event_id, station_id, outlook, closes_at FROM engine_event_state"
        )
        # A city can list several stations (Denver: KDEN, KBKF) while its
        # markets resolve on one; the others are shown only when none of the
        # city's stations has an event.
        with_events = {row["station_id"] for row in rows}
        cities_with_events = {
            station.city for station in trading_stations() if station.station_id in with_events
        }
        stations = [
            {
                "station_id": station.station_id,
                "icao": station.icao,
                "city": station.city,
                "timezone": station.timezone,
                "unit": station.unit.value,
                "lat": station.latitude,
                "lon": station.longitude,
            }
            for station in trading_stations()
            if station.latitude is not None
            and station.longitude is not None
            and (station.station_id in with_events or station.city not in cities_with_events)
        ]
        return {
            "now": now,
            "stations": stations,
            "events": {
                row["event_id"]: {
                    "timezone": _timezone(row["station_id"]),
                    "outlook": _outlook(row["outlook"]),
                    "closes_at": row["closes_at"].astimezone(UTC) if row["closes_at"] else None,
                }
                for row in rows
            },
        }

    def observations(self, event_id: str, now: datetime) -> dict[str, Any] | None:
        events = self._rows(
            """
            SELECT event_id, station_id, icao, city, target_date, unit, max_so_far,
                   outlook, brackets
            FROM engine_event_state WHERE event_id = %s
            """,
            (event_id,),
        )
        if not events:
            return None
        event = events[0]
        timezone = _timezone(event["station_id"])
        target: date = event["target_date"]
        unit = Unit(event["unit"])
        start, end = _local_day_bounds(target, timezone)
        reports = self._rows(
            """
            SELECT observed_at_utc, report_type, raw, temp_c
            FROM metar_reports
            WHERE station_icao = %s AND observed_at_utc >= %s AND observed_at_utc < %s
            ORDER BY observed_at_utc
            """,
            (event["icao"], start, min(end, now)),
        )
        rows = [
            ObservationRow(
                row["observed_at_utc"], row["report_type"], row["raw"], row["temp_c"]
            )
            for row in reports
        ]
        max_so_far = event["max_so_far"]
        return {
            "event_id": event["event_id"],
            "icao": event["icao"],
            "city": event["city"],
            "target_date": target,
            "unit": unit.value,
            "timezone": timezone,
            "day_start": start,
            "now_minute": now_minute(now, timezone=timezone, target=target),
            "max_so_far": float(max_so_far) if max_so_far is not None else None,
            "outlook": _outlook(event["outlook"]),
            "bounds": bracket_bounds(event["brackets"] or []),
            "points": observation_series(rows, timezone=timezone, unit=unit, target=target),
        }
