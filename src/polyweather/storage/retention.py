"""Retention windows for the append-only tables of the store.

Every table that only grows has one :class:`RetentionSpec` here (or, for the
two older pruners ``prune_quote_ticks.py`` and ``prune_wss_book_updates.py``,
its own SQL that takes the same :func:`prune_lock`). Each product script in
``scripts/prune_*.py`` is a thin wrapper, so a window is defined once.

* ``trade_ticks`` keeps 8 days, the same window as ``quote_ticks``.

Retention is a deletion of the oldest rows only: a row is never rewritten.
Every window is a floor as well (``min_keep``): a shorter run is rejected
instead of silently dropping data a reader needs.

Overlapping cron/systemd runs must not delete the same table twice. Every
pruner wraps its work in :func:`prune_lock`, a session-level
``pg_try_advisory_lock`` keyed by the table name: the second run skips cleanly
with exit code 0 instead of waiting or racing.

A run that actually applied deletion records one ``data_health`` row per
table, source ``prune_<table>`` (see :func:`prune_health_source`), through
:func:`record_prune_health`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from polyweather.storage import default_dsn
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = default_dsn()


@dataclass(frozen=True)
class RetentionSpec:
    """One append-only table, its window and the rows it must never delete."""

    name: str
    table: str
    age_column: str
    keep: timedelta
    min_keep: timedelta
    batch_size: int
    guard: str | None
    reason: str

    @property
    def keep_days(self) -> float:
        return self.keep.total_seconds() / 86_400

    @property
    def min_keep_days(self) -> float:
        return self.min_keep.total_seconds() / 86_400


RETENTION_SPECS: tuple[RetentionSpec, ...] = (
    RetentionSpec(
        name="trade_ticks",
        table="trade_ticks",
        age_column="received_at",
        keep=timedelta(days=8),
        min_keep=timedelta(days=8),
        batch_size=100_000,
        guard=None,
        reason=(
            "Forward WSS trades are recorded next to quote_ticks; 8 days is the "
            "quote_ticks window, so both tick tables cover the same period."
        ),
    ),
)

_SPECS_BY_NAME = {spec.name: spec for spec in RETENTION_SPECS}

LOCK_SKIP_REASON = "advisory lock held by another retention run"
"""Reason reported by every pruner that found its advisory lock taken."""


def prune_health_source(table: str) -> str:
    """``data_health`` source of one table's scheduled retention run."""
    return f"prune_{table}"


def get_spec(name: str) -> RetentionSpec:
    """Return the retention window registered for ``name``."""
    try:
        return _SPECS_BY_NAME[name]
    except KeyError:
        raise KeyError(f"unknown retention window: {name}") from None


def prune_lock_key(name: str) -> int:
    """Return the stable signed 64-bit advisory lock key for one table."""
    digest = hashlib.sha256(f"polyweather.retention.{name}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextmanager
def prune_lock(conn: Any, name: str) -> Iterator[bool]:
    """Hold the retention advisory lock for ``name``; yield whether it was taken.

    A session-level ``pg_try_advisory_lock`` is released when the connection
    closes, so a crashed pruner cannot leave the lock behind.
    """
    key = prune_lock_key(name)
    row = conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()
    acquired = bool(row and row[0])
    if not acquired:
        yield False
        return
    try:
        yield True
    finally:
        _release_lock(conn, key)


def _release_lock(conn: Any, key: int) -> None:
    """Release the session lock without masking the pruner's own failure.

    A failed transaction cannot execute the unlock; the connection close is the
    fallback that releases it, so the original error is what the caller sees.
    """
    try:
        conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
        conn.commit()
    except psycopg.Error:
        conn.rollback()


def _where(spec: RetentionSpec) -> str:
    clause = f"{spec.table}.{spec.age_column} < %(cutoff)s"
    if spec.guard:
        clause = f"{clause}\n    AND ({spec.guard}\n    )"
    return clause


def _count_sql(spec: RetentionSpec) -> str:
    return f"SELECT count(*) FROM {spec.table} WHERE {_where(spec)}"


def _delete_sql(spec: RetentionSpec) -> str:
    return f"""
    WITH old AS (
        SELECT ctid FROM {spec.table} WHERE {_where(spec)}
        LIMIT %(batch)s
    )
    DELETE FROM {spec.table} t
    USING old
    WHERE t.ctid = old.ctid
    """


def validate_window(
    spec: RetentionSpec,
    *,
    keep: timedelta | None = None,
    batch_size: int | None = None,
) -> tuple[timedelta, int]:
    """Return the effective ``(keep, batch_size)`` or raise ``ValueError``."""
    effective_keep = spec.keep if keep is None else keep
    effective_batch = spec.batch_size if batch_size is None else batch_size
    if effective_keep < spec.min_keep:
        raise ValueError(
            f"{spec.name} keep must be at least {spec.min_keep_days:g} days "
            f"to preserve its readers, got {effective_keep.total_seconds() / 86_400:g}",
        )
    if effective_batch < 1:
        raise ValueError("batch_size must be at least 1")
    return effective_keep, effective_batch


def prune(
    store: PostgresStore,
    spec: RetentionSpec,
    *,
    keep: timedelta | None = None,
    batch_size: int | None = None,
    apply: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Count or delete ``spec`` rows older than ``keep``; delete only on ``apply``."""
    effective_keep, effective_batch = validate_window(
        spec,
        keep=keep,
        batch_size=batch_size,
    )
    cutoff = (now or datetime.now(UTC)) - effective_keep
    params = {"cutoff": cutoff, "batch": effective_batch}
    result: dict[str, Any] = {
        "table": spec.table,
        "keep_days": effective_keep.total_seconds() / 86_400,
        "cutoff": cutoff.isoformat(),
        "batch_size": effective_batch,
        "applied": apply,
        "candidates": None,
        "deleted": 0,
        "batches": 0,
    }
    if not apply:
        row = store.conn.execute(_count_sql(spec), params).fetchone()
        result["candidates"] = int(row[0]) if row else 0
        return result

    deleted = 0
    batches = 0
    while True:
        cursor = store.conn.execute(_delete_sql(spec), params)
        removed = int(cursor.rowcount)
        store.conn.commit()
        deleted += removed
        batches += 1
        if removed < effective_batch:
            break
    result["deleted"] = deleted
    result["batches"] = batches
    return result


def skipped_result(
    name: str,
    *,
    keep_days: float | None = None,
    keep_hours: float | None = None,
) -> dict[str, Any]:
    """Return the result of a run that skipped because the lock was taken.

    Carries the window the skipped run would have used (``keep_days`` for the
    spec-driven pruners, ``keep_days`` or ``keep_hours`` for the legacy ones),
    so a skip reports the same window fields as a real run, plus the same
    ``skipped <table>: <reason>`` line and JSON shape everywhere.
    """
    window: dict[str, float] = {}
    if keep_days is not None:
        window["keep_days"] = keep_days
    if keep_hours is not None:
        window["keep_hours"] = keep_hours
    return {
        "table": name,
        **window,
        "applied": False,
        "candidates": None,
        "deleted": 0,
        "batches": 0,
        "skipped": True,
        "reason": LOCK_SKIP_REASON,
    }


def record_prune_health(store: PostgresStore, table: str) -> None:
    """Upsert ``table``'s retention health row after an applied run.

    Only an applied run that pruned the table records it: a dry run and a run
    that skipped the table because another retention process held its lock are
    not evidence that the scheduled job works, so they leave the previous row
    and its age alone and the healthcheck reports the job as stale instead.
    """
    store.record_health(
        prune_health_source(table),
        last_ts=datetime.now(UTC),
        status="ok",
    )
    store.commit()


def report(results: Sequence[dict[str, Any]], *, as_json: bool) -> None:
    """Print retention results as JSON or as one line per table.

    Also used by the two legacy pruners (``prune_quote_ticks``,
    ``prune_wss_book_updates``), whose results keep their window in
    ``keep_days`` or ``keep_hours`` instead of deriving it from a spec.
    """
    if as_json:
        payload: Any = results[0] if len(results) == 1 else {"tables": list(results)}
        print(json.dumps(payload, indent=2, sort_keys=True))
        return
    for result in results:
        keep_key = "keep_days" if "keep_days" in result else "keep_hours"
        if result.get("skipped"):
            print(f"skipped {result['table']}: {result['reason']}")
        elif result["applied"]:
            print(
                f"deleted={result['deleted']} rows from {result['table']} older than "
                f"{result['cutoff']} ({keep_key}={result[keep_key]:g}, "
                f"batches={result['batches']})",
            )
        else:
            print(
                f"would delete={result['candidates']} rows from {result['table']} older "
                f"than {result['cutoff']} ({keep_key}={result[keep_key]:g}; pass --apply)",
            )


def run_retention_cli(
    specs: Sequence[RetentionSpec],
    *,
    description: str,
    argv: Sequence[str] | None = None,
) -> int:
    """Run the dry run or the apply for ``specs`` and print one result per table."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--keep-days",
        type=float,
        default=None,
        help="retention window in days (default: the documented window per table)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="rows per committed delete batch (default: the documented batch)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="delete rows older than the cutoff (default: dry run)",
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args(argv)

    keep = None if args.keep_days is None else timedelta(days=args.keep_days)
    effective: dict[str, timedelta] = {}
    for spec in specs:
        try:
            effective_keep, _batch = validate_window(
                spec,
                keep=keep,
                batch_size=args.batch_size,
            )
        except ValueError as exc:
            parser.error(str(exc))
        effective[spec.name] = effective_keep

    results: list[dict[str, Any]] = []
    with PostgresStore(args.dsn) as store:
        for spec in specs:
            with prune_lock(store.conn, spec.name) as acquired:
                if not acquired:
                    # Report the window this run actually requested, so a skipped
                    # run with --keep-days matches the run it stands in for.
                    results.append(
                        skipped_result(
                            spec.name,
                            keep_days=effective[spec.name].total_seconds() / 86_400,
                        ),
                    )
                    continue
                results.append(
                    prune(
                        store,
                        spec,
                        keep=keep,
                        batch_size=args.batch_size,
                        apply=args.apply,
                    ),
                )
        if args.apply:
            for spec, result in zip(specs, results, strict=True):
                if not result.get("skipped"):
                    record_prune_health(store, spec.name)
    report(results, as_json=args.json)
    return 0
