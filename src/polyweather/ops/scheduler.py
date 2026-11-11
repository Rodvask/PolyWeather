"""Pure scheduling logic for the daily shadow cycle.

The scheduler deliberately keeps time arithmetic out of the CLI so it can be
tested without sleeping or touching the database. All schedules are UTC; the
station-local day boundary is handled inside ``shadow_cycle.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta


def parse_daily_time(value: str) -> time:
    """Parse a strict ``HH:MM`` UTC time.

    Args:
        value: Time string such as ``12:00``.

    Raises:
        ValueError: If the value is not a valid hour/minute time.
    """
    try:
        parsed = time.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"invalid daily time {value!r}; expected HH:MM") from exc
    if parsed.tzinfo is not None or parsed.second or parsed.microsecond:
        raise ValueError(f"invalid daily time {value!r}; expected HH:MM in UTC")
    return parsed.replace(tzinfo=UTC)


def next_daily_run(now: datetime, at: time) -> datetime:
    """Return the next occurrence of ``at`` strictly after ``now``.

    ``now`` must be timezone-aware. A naive ``at`` is interpreted as UTC.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    now_utc = now.astimezone(UTC)
    candidate = datetime.combine(now_utc.date(), at.replace(tzinfo=None), tzinfo=UTC)
    if candidate <= now_utc:
        candidate += timedelta(days=1)
    return candidate


def missed_daily_run(
    now: datetime,
    at: time,
    last_success: datetime | None,
) -> bool:
    """Return whether today's occurrence passed without a successful run.

    Used on daemon startup so a restart after the configured time still runs
    the cycle instead of waiting almost 24 hours. A success from any time today
    (including a catch-up or manual run) suppresses another cycle.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    now_utc = now.astimezone(UTC)
    scheduled_today = datetime.combine(now_utc.date(), at.replace(tzinfo=None), tzinfo=UTC)
    if now_utc < scheduled_today:
        return False
    if last_success is None:
        return True
    last_utc = (
        last_success.astimezone(UTC)
        if last_success.tzinfo is not None
        else last_success.replace(tzinfo=UTC)
    )
    return last_utc.date() < now_utc.date()
