#!/usr/bin/env python
"""Evaluate Gate G1 from persisted data and a deterministic fill-engine replay.

The gate is intentionally read-only. A failed check is evidence, not an error:
the process exits non-zero so automation cannot promote a model while the
dataset or feed still violates the gate.

Definitions:
- active markets: live Gamma current/future listing compared with the latest
  snapshot by market id and token ids; requires ``--live-gamma`` for a pass.
- live book gap: per-token WSS snapshot cadence over the last 24 hours,
  restricted to quote-active tokens and requiring full coverage; a snapshot is
  only written when the book changed and at most once per collector interval,
  so the gap threshold is two intervals plus slack, and the per-token maximum
  is informational. A separate global WSS gap is informational.
- quote gap: top-of-book quote event gaps over the last 24 hours.
- METAR freshness: point-in-time age of each station's latest AWC report,
  sampled once per minute; a report is visible only after its ``fetched_at``.
  The pass uses the rolling 24 h per-station p95 with a 5-minute publication
  tolerance on the routine 60-minute cadence (p95 < 65 min); without the
  tolerance a healthy hourly feed reaches 60 min plus publication lag. The
  full period since the first fetch is also reported so a short window cannot
  hide an outage.
- price backfill: consecutive ``price_history`` gaps above one day.
- labels vs resolutions: settlement audit on the closed highest sample.
- leakage: persisted prediction timing audit.
- deterministic replay: the same persisted closed window replayed twice through
  Nautilus with the same stdout hash.
- rate limits: configured collector cadence against published Polymarket
  limits (static budget; runtime 429s are not persisted).

Example:
    .venv/bin/python scripts/gate_g1.py --live-gamma
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from polyweather.data.gamma import GammaClient, GammaEvent, parse_gamma_event  # noqa: E402
from polyweather.domain.stations import initial_stations  # noqa: E402
from polyweather.ops.gaps import gaps, summary  # noqa: E402
from polyweather.storage.postgres import PostgresStore  # noqa: E402
from scripts.audit_settlement_alignment import settlement_alignment_counts  # noqa: E402
from scripts.collect import _current_events, _select_events  # noqa: E402
from scripts.leakage_audit import scan_persisted_runs  # noqa: E402

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
CITIES = {"los-angeles", "houston", "denver", "seattle", "miami"}
LABEL_START = date(2026, 10, 4)
LABEL_END = date(2026, 11, 8)
REPLAY_START = "2026-11-08"
REPLAY_END = "2026-11-08"
QUOTE_INTERVAL_S = 240.0
MIN_ACTIVE_QUOTE_UPDATES = 100
GAMMA_PAGES = 30
METAR_INTERVAL_S = 60.0
METAR_REPORT_CADENCE_S = 3_600.0
METAR_PUBLICATION_TOLERANCE_S = 300.0
METAR_FRESHNESS_S = METAR_REPORT_CADENCE_S + METAR_PUBLICATION_TOLERANCE_S
CLOB_BOOK_LIMIT_10S = 1_500
GAMMA_EVENTS_LIMIT_10S = 500
MAX_LIMIT_FRACTION = 0.5
# The collector stores at most one full-book snapshot per token per interval and
# only when the book changed, so consecutive snapshots are normally one
# interval apart. Slack covers batching jitter and a quiet book that changes
# just after a write.
WSS_SNAPSHOT_INTERVAL_S = 60.0
WSS_SNAPSHOT_SLACK_S = 30.0
WSS_SNAPSHOT_GAP_S = 2 * WSS_SNAPSHOT_INTERVAL_S + WSS_SNAPSHOT_SLACK_S


@dataclass(frozen=True, slots=True)
class GateCheck:
    name: str
    status: str
    detail: str
    metrics: dict[str, Any] = field(default_factory=dict)


async def _fetch_live_events() -> tuple[GammaEvent, ...]:
    async with GammaClient(timeout=30) as gamma:
        return await gamma.fetch_weather_events(limit=100, max_pages=30)


def _active_markets(
    store: PostgresStore,
    *,
    live_events: tuple[GammaEvent, ...] | None,
    live_error: str | None = None,
) -> GateCheck:
    rows = store.conn.execute(
        """
        SELECT DISTINCT ON (event_id) raw
        FROM event_snapshots
        WHERE active = true
        ORDER BY event_id, observed_at DESC
        """,
    ).fetchall()
    events = _current_events(tuple(parse_gamma_event(row[0]) for row in rows))
    markets = [
        market
        for event in events
        if not event.closed
        for market in event.markets
        if not market.closed
    ]
    tracked = sum(
        bool(market.token_ids)
        and market.version in {"v1", "v2"}
        and market.tick_size is not None
        and market.min_order_size is not None
        and bool(market.condition_id)
        for market in markets
    )
    metrics: dict[str, Any] = {
        "snapshot_active_events": sum(not event.closed for event in events),
        "snapshot_active_markets": len(markets),
        "snapshot_tracked": tracked,
        "snapshot_coverage": tracked / len(markets) if markets else 0.0,
    }
    if live_events is None:
        detail = (
            f"live Gamma failed: {live_error}"
            if live_error
            else (
                f"snapshot-only: {tracked}/{len(markets)} have metadata; "
                "run with --live-gamma to compare discovery"
            )
        )
        return GateCheck("active_markets", "blocked", detail, metrics)
    current_live = _current_events(live_events)
    live = {
        market.market_id: market
        for event in current_live
        if not event.closed
        for market in event.markets
        if not market.closed
    }
    snapshot = {market.market_id: market for market in markets if market.market_id}
    missing = sorted(set(live) - set(snapshot))
    token_mismatch = sorted(
        market_id
        for market_id in set(live) & set(snapshot)
        if set(live[market_id].token_ids) != set(snapshot[market_id].token_ids)
    )
    covered = len(live) - len(missing) - len(token_mismatch)
    coverage = covered / len(live) if live else 0.0
    passed = bool(live) and coverage == 1.0
    metrics.update(
        {
            "live_active_events": sum(not event.closed for event in current_live),
            "live_active_markets": len(live),
            "live_covered": covered,
            "live_coverage": coverage,
            "missing_market_ids": missing[:20],
            "token_mismatch_ids": token_mismatch[:20],
        },
    )
    return GateCheck(
        "active_markets",
        "pass" if passed else "fail",
        (
            f"live Gamma {covered}/{len(live)} open markets match the latest "
            f"snapshot by id and token; {len(missing)} missing, "
            f"{len(token_mismatch)} token mismatches"
        ),
        metrics,
    )


def _quote_gap(store: PostgresStore, *, now: datetime, hours: float) -> GateCheck:
    start = now - timedelta(hours=hours)
    timestamps = [
        row[0]
        for row in store.conn.execute(
            """
            SELECT observed_at
            FROM quote_ticks
            WHERE observed_at >= %s AND observed_at <= %s
            ORDER BY observed_at
            """,
            (start, now),
        ).fetchall()
    ]
    stats = summary(gaps(timestamps, warmup_minutes=5.0))
    passed = bool(stats["n_gaps"]) and stats["p95_s"] < 5.0 and stats["max_s"] < 120.0
    return GateCheck(
        "quote_gap",
        "pass" if passed else "fail",
        (f"p95={stats['p95_s']:.2f}s max={stats['max_s']:.2f}s over {stats['n_gaps']} gaps"),
        stats,
    )


def _wss_book_gap(store: PostgresStore, *, now: datetime, hours: float) -> GateCheck:
    start = now - timedelta(hours=hours)
    first, last, count = store.conn.execute(
        """
        SELECT min(received_at), max(received_at), count(*)
        FROM wss_book_updates
        """,
    ).fetchone()
    if first is None or count == 0:
        return GateCheck(
            "live_book_gap",
            "blocked",
            "no WSS book updates persisted",
            {"window_start": start.isoformat(), "first": None, "last": None},
        )
    if first > start:
        return GateCheck(
            "live_book_gap",
            "blocked",
            (
                f"insufficient WSS window: first={first.isoformat()} "
                f"required_start={start.isoformat()}"
            ),
            {
                "window_start": start.isoformat(),
                "first": first.isoformat(),
                "last": last.isoformat(),
                "rows": int(count),
            },
        )
    quote_tokens = {
        str(row[0])
        for row in store.conn.execute(
            """
            SELECT token_id
            FROM quote_ticks
            WHERE received_at >= %s AND received_at <= %s
            GROUP BY token_id
            HAVING count(*) >= %s
            """,
            (start, now, MIN_ACTIVE_QUOTE_UPDATES),
        ).fetchall()
    }
    if not quote_tokens:
        return GateCheck(
            "live_book_gap",
            "blocked",
            "no quote-active tokens in the WSS window",
            {"window_start": start.isoformat(), "quote_tokens": 0},
        )
    rows = store.conn.execute(
        """
        SELECT token_id, received_at
        FROM wss_book_updates
        WHERE received_at >= %s AND received_at <= %s
          AND is_snapshot IS TRUE
          AND token_id = ANY(%s)
        ORDER BY token_id, received_at
        """,
        (start, now, sorted(quote_tokens)),
    ).fetchall()
    by_token: dict[str, list[datetime]] = defaultdict(list)
    for token_id, received_at in rows:
        by_token[str(token_id)].append(received_at)
    covered = {
        token_id for token_id, timestamps in by_token.items() if len(timestamps) >= 2
    }
    coverage = len(covered) / len(quote_tokens)
    all_gaps: list[float] = []
    for timestamps in by_token.values():
        all_gaps.extend(gaps(timestamps, warmup_minutes=5.0))
    stats = summary(all_gaps)
    passed = (
        bool(stats["n_gaps"])
        and stats["p95_s"] < WSS_SNAPSHOT_GAP_S
        and coverage == 1.0
    )
    return GateCheck(
        "live_book_gap",
        "pass" if passed else "fail",
        (
            f"snapshot cadence p95={stats['p95_s']:.2f}s "
            f"max={stats['max_s']:.2f}s (max informational) "
            f"gate={WSS_SNAPSHOT_GAP_S:.0f}s coverage={len(covered)}/{len(quote_tokens)} "
            f"over {stats['n_gaps']} gaps"
        ),
        {
            **stats,
            "tokens_with_book": len(by_token),
            "tokens_with_gaps": len(covered),
            "quote_tokens": len(quote_tokens),
            "coverage": coverage,
            "rows": len(rows),
            "snapshot_interval_s": WSS_SNAPSHOT_INTERVAL_S,
            "snapshot_gap_s": WSS_SNAPSHOT_GAP_S,
            "max_informational": True,
        },
    )


def _wss_book_global_gap(
    store: PostgresStore,
    *,
    now: datetime,
    hours: float,
) -> GateCheck:
    start = now - timedelta(hours=hours)
    timestamps = [
        row[0]
        for row in store.conn.execute(
            """
            SELECT received_at
            FROM wss_book_updates
            WHERE received_at >= %s AND received_at <= %s
            ORDER BY received_at
            """,
            (start, now),
        ).fetchall()
    ]
    stats = summary(gaps(timestamps, warmup_minutes=5.0))
    return GateCheck(
        "wss_book_global_gap",
        "info",
        (
            f"global p95={stats['p95_s']:.2f}s max={stats['max_s']:.2f}s "
            f"over {stats['n_gaps']} gaps / {len(timestamps)} rows"
        ),
        {**stats, "rows": len(timestamps), "informational": True},
    )


def _metar_ages(
    store: PostgresStore,
    *,
    start: datetime,
    now: datetime,
    stations: tuple[str, ...],
) -> tuple[dict[str, list[float]], int]:
    rows = store.conn.execute(
        """
        WITH stations(station_icao) AS (SELECT unnest(%s::text[])),
             buckets AS (
                 SELECT generate_series(
                     %s::timestamptz,
                     %s::timestamptz,
                     interval '1 minute'
                 ) AS sampled_at
             )
        SELECT buckets.sampled_at, stations.station_icao,
               (
                   SELECT max(reports.observed_at_utc)
                   FROM metar_reports AS reports
                   WHERE reports.station_icao = stations.station_icao
                     AND reports.source = 'aviationweather'
                     AND reports.fetched_at <= buckets.sampled_at
                     AND reports.observed_at_utc <= buckets.sampled_at
               ) AS latest
        FROM buckets
        CROSS JOIN stations
        """,
        (list(stations), start, now),
    ).fetchall()
    ages: dict[str, list[float]] = defaultdict(list)
    missing = 0
    for sampled_at, station, latest in rows:
        if latest is None:
            missing += 1
        else:
            ages[str(station)].append((sampled_at - latest).total_seconds())
    return ages, missing


def _metar_freshness(store: PostgresStore, *, now: datetime, hours: float) -> GateCheck:
    stations = tuple(station.icao for station in initial_stations())
    ages, missing = _metar_ages(
        store,
        start=now - timedelta(hours=hours),
        now=now,
        stations=stations,
    )
    per_station = {station: summary(values) for station, values in sorted(ages.items())}
    combined = summary([age for values in ages.values() for age in values])
    worst = max(per_station.items(), key=lambda item: item[1]["p95_s"], default=(None, {}))
    passed = bool(per_station) and all(
        stats["p95_s"] < METAR_FRESHNESS_S for stats in per_station.values()
    )

    first_fetch = store.conn.execute(
        "SELECT min(fetched_at) FROM metar_reports WHERE source = 'aviationweather'",
    ).fetchone()[0]
    full_ages, full_missing = _metar_ages(
        store,
        start=first_fetch or now - timedelta(hours=hours),
        now=now,
        stations=stations,
    )
    full_per_station = {
        station: summary(values) for station, values in sorted(full_ages.items())
    }
    full_combined = summary([age for values in full_ages.values() for age in values])
    full_worst = max(
        full_per_station.items(),
        key=lambda item: item[1]["p95_s"],
        default=(None, {}),
    )
    return GateCheck(
        "metar_freshness",
        "pass" if passed else "fail",
        (
            f"24h worst station p95={worst[1].get('p95_s', 0.0) / 60:.1f} min "
            f"({worst[0]}); combined p95={combined['p95_s'] / 60:.1f} min; "
            f"max={combined['max_s'] / 60:.1f} min; full-period p95="
            f"{full_combined['p95_s'] / 60:.1f} min, max={full_combined['max_s'] / 60:.1f} min"
        ),
        {
            "window_hours": hours,
            "method": "1-minute point-in-time buckets; per-station nearest-rank p95",
            "threshold_s": METAR_FRESHNESS_S,
            "publication_tolerance_s": METAR_PUBLICATION_TOLERANCE_S,
            "per_station": per_station,
            "combined": combined,
            "missing_samples": missing,
            "stations": list(stations),
            "full_period": {
                "start": first_fetch.isoformat() if first_fetch else None,
                "per_station": full_per_station,
                "combined": full_combined,
                "missing_samples": full_missing,
                "worst_station": full_worst[0],
            },
        },
    )


def _price_backfill(store: PostgresStore) -> GateCheck:
    points, first, last, tokens = store.conn.execute(
        """
        SELECT count(*), min(observed_at), max(observed_at), count(DISTINCT token_id)
        FROM price_history
        """,
    ).fetchone()
    long_gaps = store.conn.execute(
        """
        SELECT count(*)
        FROM (
            SELECT observed_at
                   - lag(observed_at) OVER (
                       PARTITION BY token_id ORDER BY observed_at
                   ) AS gap
            FROM price_history
        ) AS gaps
        WHERE gap > interval '1 day'
        """,
    ).fetchone()[0]
    passed = int(points) > 0 and int(long_gaps) == 0
    return GateCheck(
        "price_backfill",
        "pass" if passed else "fail",
        f"{int(points)} points / {int(tokens)} tokens; {int(long_gaps)} gaps > 1 day",
        {
            "points": int(points),
            "tokens": int(tokens),
            "first": first.isoformat() if first else None,
            "last": last.isoformat() if last else None,
            "gaps_over_one_day": int(long_gaps),
        },
    )


def _labels(store: PostgresStore) -> GateCheck:
    counts, _ = settlement_alignment_counts(
        store,
        start=LABEL_START,
        end=LABEL_END,
        cities=CITIES,
        kinds={"highest"},
    )
    checked = counts["checked"]
    match = counts["match"]
    rate = match / checked if checked else 0.0
    passed = checked > 0 and rate >= 0.99
    return GateCheck(
        "labels_vs_resolutions",
        "pass" if passed else "fail",
        f"{match}/{checked} checked winners contain the settlement label ({rate:.2%})",
        {"checked": checked, "match": match, "rate": rate},
    )


def _leakage(store: PostgresStore) -> GateCheck:
    runs, brackets, violations = scan_persisted_runs(store)
    passed = runs > 0 and not violations
    by_check = Counter(violation.check for violation in violations)
    return GateCheck(
        "leakage",
        "pass" if passed else "fail",
        f"{len(violations)} violations across {runs} runs / {brackets} predictions",
        {
            "runs": runs,
            "predictions": brackets,
            "violations": len(violations),
            "by_check": dict(sorted(by_check.items())),
        },
    )


def _deterministic_replay(dsn: str) -> GateCheck:
    command = [
        sys.executable,
        str(ROOT / "scripts" / "benchmark_closed.py"),
        "--start",
        REPLAY_START,
        "--end",
        REPLAY_END,
        "--economic",
        "--nautilus",
    ]
    env = {**os.environ, "DATABASE_URL": dsn}
    outputs: list[str] = []
    for _ in range(2):
        try:
            result = subprocess.run(
                command,
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=180,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return GateCheck("deterministic_replay", "blocked", "replay timed out")
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().splitlines()[-1:]
            return GateCheck(
                "deterministic_replay",
                "blocked",
                f"replay failed: {detail[0] if detail else 'unknown error'}",
            )
        outputs.append(result.stdout)
    if "max_abs_diff" not in outputs[0]:
        return GateCheck(
            "deterministic_replay",
            "blocked",
            "replay produced no Nautilus economic rows",
        )
    digest = hashlib.sha256(outputs[0].encode()).hexdigest()
    same = outputs[0] == outputs[1]
    return GateCheck(
        "deterministic_replay",
        "pass" if same else "fail",
        f"two runs {'matched' if same else 'differed'}; sha256={digest[:16]}",
        {"sha256": digest, "window": [REPLAY_START, REPLAY_END], "identical": same},
    )


def _rate_limits(store: PostgresStore) -> GateCheck:
    events = store.latest_events(active=True)
    selected = _select_events(
        _current_events(events),
        target_date=None,
        kinds={"highest", "lowest"},
    )
    book_tokens = sum(
        1
        for rows in selected.values()
        for event in rows
        for market in event.markets
        if market.yes_token is not None
    )
    clob_per_10s = book_tokens * 10.0 / QUOTE_INTERVAL_S
    gamma_per_10s = GAMMA_PAGES * 10.0 / QUOTE_INTERVAL_S
    metar_per_10s = 10.0 / METAR_INTERVAL_S
    clob_fraction = clob_per_10s / CLOB_BOOK_LIMIT_10S
    gamma_fraction = gamma_per_10s / GAMMA_EVENTS_LIMIT_10S
    passed = (
        bool(book_tokens)
        and clob_fraction < MAX_LIMIT_FRACTION
        and gamma_fraction < MAX_LIMIT_FRACTION
    )
    return GateCheck(
        "cost_rate_limits",
        "pass" if passed else "fail",
        (
            f"CLOB /book {clob_per_10s:.2f}/10s ({clob_fraction:.3%}) and "
            f"Gamma {gamma_per_10s:.2f}/10s ({gamma_fraction:.3%}) of published "
            f"limits; METAR {metar_per_10s:.3f}/10s"
        ),
        {
            "book_tokens": book_tokens,
            "clob_per_10s": clob_per_10s,
            "clob_limit_fraction": clob_fraction,
            "gamma_per_10s": gamma_per_10s,
            "gamma_limit_fraction": gamma_fraction,
            "metar_per_10s": metar_per_10s,
            "notes": "static cadence; runtime 429s are not persisted",
        },
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--hours", type=float, default=24.0)
    parser.add_argument(
        "--live-gamma",
        action="store_true",
        help="compare the latest snapshot with a live Gamma active listing",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.hours < 24:
        parser.error("Gate G1 requires --hours >= 24")

    live_events: tuple[GammaEvent, ...] | None = None
    live_error: str | None = None
    if args.live_gamma:
        try:
            live_events = asyncio.run(_fetch_live_events())
        except Exception as exc:
            live_error = f"{type(exc).__name__}: {exc}"

    now = datetime.now(UTC)
    with PostgresStore(args.dsn) as store:
        checks = [
            _active_markets(store, live_events=live_events, live_error=live_error),
            _quote_gap(store, now=now, hours=args.hours),
            _wss_book_gap(store, now=now, hours=args.hours),
            _wss_book_global_gap(store, now=now, hours=args.hours),
            _metar_freshness(store, now=now, hours=args.hours),
            _price_backfill(store),
            _labels(store),
            _leakage(store),
            _deterministic_replay(args.dsn),
            _rate_limits(store),
        ]

    overall = "pass"
    if any(check.status == "fail" for check in checks):
        overall = "fail"
    elif any(check.status == "blocked" for check in checks):
        overall = "blocked"
    report = {
        "gate": "G1",
        "status": overall,
        "evaluated_at": now.isoformat(),
        "windows": {
            "quotes_hours": args.hours,
            "metar_hours": args.hours,
            "labels": [LABEL_START.isoformat(), LABEL_END.isoformat()],
            "replay": [REPLAY_START, REPLAY_END],
            "live_gamma": args.live_gamma,
        },
        "checks": [asdict(check) for check in checks],
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Gate G1: {overall.upper()}")
        for check in checks:
            print(f"{check.status.upper():7} {check.name}: {check.detail}")
    return 0 if overall == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
