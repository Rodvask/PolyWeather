#!/usr/bin/env python
"""Run one daily shadow cycle: build artifacts, collect books, predict, fill, settle.

The cycle is intentionally a thin orchestrator over the tested CLIs. It does
not place orders. Artifacts are built/verified before market collection, but
predictions are persisted after books are captured, so each decision sees the
books observed at decision time. After settlement it writes the pooled shadow
report to ``artifacts/shadow/report-<target>.json``. A dry run prints every
command and stops before touching the network or the database.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from polyweather.domain.stations import initial_stations
from polyweather.ops.shadow_report import shadow_report_path
from polyweather.storage.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SHORTLIST_ICAOS = frozenset({"KLAX", "KHOU", "KDEN", "KSEA", "KMIA"})


def _command(*parts: object) -> list[str]:
    return [str(part) for part in parts]


def _run(command: list[str], *, env: dict[str, str]) -> None:
    print("$ " + " ".join(shlex.quote(part) for part in command))
    result = subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )
    if result.stdout.strip():
        print(result.stdout.rstrip())
    if result.stderr.strip():
        print(result.stderr.rstrip(), file=sys.stderr)
    if result.returncode != 0:
        raise RuntimeError(f"command failed with exit code {result.returncode}")


def _select_daily_runs(
    store: PostgresStore,
    *,
    start: date,
    end: date,
) -> list[tuple[int, date]]:
    """Return one ensemble run per target date.

    Selecting the latest run *per station* can return two runs for the same
    target: a newer partial run and an older complete one. ``shadow_fills``
    then fills the full older run too, duplicating events that are also in the
    newer run and double-counting exposure in ``shadow_portfolio``. Choose the
    run that covers the most station/statistic ladders, breaking ties by
    freshness, so a partial refresh never creates a second set of BUYs.
    """
    rows = store.conn.execute(
        """
        SELECT DISTINCT ON (target_date) run_id, target_date
        FROM (
            SELECT r.target_date, r.run_id, max(r.as_of) AS as_of,
                   count(DISTINCT p.station_id) AS stations,
                   count(DISTINCT (p.station_id, p.statistic)) AS ladders
            FROM prediction_runs r
            JOIN bracket_predictions p ON p.run_id = r.run_id
            WHERE r.target_date BETWEEN %s AND %s
              AND r.model = 'ensemble'
            GROUP BY r.target_date, r.run_id
        ) per_run
        ORDER BY target_date, stations DESC, ladders DESC, as_of DESC,
                 run_id DESC
        """,
        (start, end),
    ).fetchall()
    return [(int(run_id), target_date) for run_id, target_date in rows]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--horizon", type=int, default=1)
    parser.add_argument("--skip-label-refresh", action="store_true")
    parser.add_argument("--skip-forecasts", action="store_true")
    parser.add_argument(
        "--label-lookback-days",
        type=int,
        default=3,
        help="re-fetch METAR and labels for this many days before the target",
    )
    parser.add_argument("--skip-collect", action="store_true")
    parser.add_argument("--skip-settle", action="store_true")
    parser.add_argument("--skip-report", action="store_true")
    parser.add_argument(
        "--calibration-candidates",
        action="store_true",
        help=(
            "persist an extra ensemble+calibration prediction run for evaluation; "
            "these predictions never create shadow fills"
        ),
    )
    parser.add_argument(
        "--statistics",
        default="highest",
        help="comma-separated highest/lowest for shadow fills (default: highest)",
    )
    parser.add_argument("--max-book-age-seconds", type=float, default=300.0)
    parser.add_argument("--max-shares", type=float, default=100.0)
    parser.add_argument("--min-order-size", type=float, default=5.0)
    parser.add_argument("--min-edge", type=float, default=0.05)
    parser.add_argument("--fee-rate", type=float, default=0.05)
    parser.add_argument(
        "--no-drift",
        action="store_true",
        help="do not apply the latest drift report to shadow sizing",
    )
    parser.add_argument(
        "--max-drift-age-days",
        type=int,
        default=3,
        help="maximum drift report age versus run as_of (default: 3)",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.horizon < 1 or args.horizon > 7:
        parser.error("--horizon must be in 1..7")
    if args.label_lookback_days < 1:
        parser.error("--label-lookback-days must be positive")
    if (args.date + timedelta(days=args.horizon - 1) - date.today()).days > 10:
        parser.error("target date is outside the 10-day previous-run window")
    if args.max_book_age_seconds <= 0:
        parser.error("--max-book-age-seconds must be positive")
    if args.max_shares <= 0:
        parser.error("--max-shares must be positive")
    if args.min_order_size < 0:
        parser.error("--min-order-size must be non-negative")
    if args.min_edge < 0:
        parser.error("--min-edge must be non-negative")
    if args.fee_rate < 0:
        parser.error("--fee-rate must be non-negative")
    if args.max_drift_age_days < 0:
        parser.error("--max-drift-age-days must be non-negative")
    statistics = {value.strip() for value in args.statistics.split(",") if value.strip()}
    if statistics - {"highest", "lowest"}:
        parser.error("--statistics must contain highest and/or lowest")
    if not statistics:
        parser.error("--statistics cannot be empty")

    env = {**os.environ, "DATABASE_URL": args.dsn}
    # A daily label is only final after the station-local day ends. Use the
    # earliest station-local yesterday so a run early in the UTC day cannot
    # train on a partial current-day label.
    local_yesterday = min(
        datetime.now(ZoneInfo(station.timezone)).date() - timedelta(days=1)
        for station in initial_stations()
        if station.icao in SHORTLIST_ICAOS
    )
    label_end = min(
        args.date - timedelta(days=1),
        date.today() - timedelta(days=1),
        local_yesterday,
    )
    label_start = label_end - timedelta(days=args.label_lookback_days - 1)
    label_commands = [
        _command(
            sys.executable,
            ROOT / "scripts" / "backfill_iem.py",
            "--start",
            label_start.isoformat(),
            "--end",
            # ``backfill_iem`` treats --end as an inclusive UTC date and reads
            # through the next midnight. A US local day ends up to 08:00 UTC
            # the following date, so include one extra UTC day.
            (label_end + timedelta(days=1)).isoformat(),
        ),
        _command(
            sys.executable,
            ROOT / "scripts" / "backfill_labels.py",
            "--start",
            label_start.isoformat(),
            "--end",
            label_end.isoformat(),
        ),
    ]
    collect_commands = [
        _command(
            sys.executable,
            ROOT / "scripts" / "collect.py",
            "--target-date",
            (args.date + timedelta(days=lead - 1)).isoformat(),
            "--kind",
            "both",
        )
        for lead in range(1, args.horizon + 1)
    ]
    forecast_command = _command(
        sys.executable,
        ROOT / "scripts" / "collect_previous.py",
        "--days-ahead",
        "10",
        "--stations",
        ",".join(sorted(SHORTLIST_ICAOS)),
    )
    refresh_command = _command(
        sys.executable,
        ROOT / "scripts" / "daily_refresh.py",
        "--date",
        args.date.isoformat(),
        "--horizon",
        args.horizon,
        "--force",
    )
    calibration_command = _command(
        sys.executable,
        ROOT / "scripts" / "daily_refresh.py",
        "--date",
        args.date.isoformat(),
        "--horizon",
        args.horizon,
        "--calibration-latest",
    )
    build_command = _command(
        sys.executable,
        ROOT / "scripts" / "daily_refresh.py",
        "--date",
        args.date.isoformat(),
        "--horizon",
        args.horizon,
        "--build-only",
    )
    report_path = shadow_report_path(args.date, ROOT)
    report_end = args.date + timedelta(days=args.horizon - 1)
    report_command = _command(
        sys.executable,
        ROOT / "scripts" / "shadow_report.py",
        "--end",
        report_end.isoformat(),
        "--json-out",
        report_path,
    )

    if args.dry_run:
        if not args.skip_label_refresh:
            for command in label_commands:
                print("$ " + " ".join(shlex.quote(part) for part in command))
        if not args.skip_forecasts:
            print("$ " + " ".join(shlex.quote(part) for part in forecast_command))
        print("$ " + " ".join(shlex.quote(part) for part in build_command))
        if not args.skip_collect:
            for command in collect_commands:
                print("$ " + " ".join(shlex.quote(part) for part in command))
        print("$ " + " ".join(shlex.quote(part) for part in refresh_command))
        if args.calibration_candidates:
            print(
                "$ " + " ".join(shlex.quote(part) for part in calibration_command)
            )
        if not args.skip_report:
            print("$ " + " ".join(shlex.quote(part) for part in report_command))
        print("dry-run: skipping run discovery, shadow_fills, settle_shadow, shadow_report")
        return 0

    if not args.skip_label_refresh:
        for command in label_commands:
            _run(command, env=env)
    if not args.skip_forecasts:
        _run(forecast_command, env=env)
    _run(build_command, env=env)
    if not args.skip_collect:
        for command in collect_commands:
            _run(command, env=env)
    _run(refresh_command, env=env)
    calibration_error: RuntimeError | None = None
    if args.calibration_candidates:
        try:
            _run(calibration_command, env=env)
        except RuntimeError as exc:
            # Calibration candidates are evaluation-only and never create
            # shadow fills. A missing/stale calibration artifact must not fail
            # the primary shadow cycle.
            calibration_error = exc
            print(
                "calibration candidate run failed; continuing with base "
                "ensemble predictions",
                file=sys.stderr,
            )

    with PostgresStore(args.dsn) as store:
        runs = _select_daily_runs(
            store,
            start=args.date,
            end=args.date + timedelta(days=args.horizon - 1),
        )
    run_ids = sorted({int(row[0]) for row in runs})
    if not run_ids:
        print(f"no ensemble prediction runs for target={args.date} horizon={args.horizon}")
        return 1

    fill_error: RuntimeError | None = None
    for run_id in run_ids:
        fill_command = _command(
            sys.executable,
            ROOT / "scripts" / "shadow_fills.py",
            "--run-id",
            run_id,
            "--max-book-age-seconds",
            args.max_book_age_seconds,
            "--max-shares",
            args.max_shares,
            "--min-order-size",
            args.min_order_size,
            "--min-edge",
            args.min_edge,
            "--fee-rate",
            args.fee_rate,
            "--statistics",
            args.statistics,
            "--persist",
        )
        if not args.no_drift:
            fill_command.extend(
                [
                    "--drift-latest",
                    "--max-drift-age-days",
                    str(args.max_drift_age_days),
                ]
            )
        try:
            _run(fill_command, env=env)
        except RuntimeError as exc:
            # A missing/stale drift snapshot blocks new paper fills, but must
            # not prevent settling or reporting decisions already recorded.
            fill_error = exc
            print(
                f"shadow_fills failed for run_id={run_id}; continuing with settlement/report",
                file=sys.stderr,
            )
            break

    if not args.skip_settle:
        _run(
            _command(
                sys.executable,
                ROOT / "scripts" / "settle_shadow.py",
                "--end",
                args.date.isoformat(),
            ),
            env=env,
        )

    if not args.skip_report:
        _run(report_command, env=env)

    suffix = " calibration_candidates=failed" if calibration_error else ""
    print(f"shadow_cycle target={args.date} runs={run_ids}{suffix}")
    if fill_error is not None:
        raise fill_error
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
