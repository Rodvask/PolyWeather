#!/usr/bin/env python
"""Audit persisted predictions for point-in-time leakage.

The checks are deliberately independent of the feature builders: they inspect
what was stored and compare it with the prediction's declared ``as_of``.

Covered:
- ``data_cutoff`` must be before the target day and before the run wall clock.
- A nowcast run must not run before its own local cutoff.
- A prediction must not be made after the target station's local day ends.
- Book quotes and shadow fills must not be observed after ``as_of``.
- The stored and config ``as_of`` / ``data_cutoff`` values must agree.

This is an audit, not a repair: a non-zero exit means the persisted artifact
violates the point-in-time contract and must not be used for evaluation.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from polyweather.domain.stations import get_station_by_id
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


@dataclass(frozen=True, slots=True)
class Violation:
    check: str
    run_id: int
    detail: str


def target_day_end_utc(target_date: date, timezone: str) -> datetime:
    """Return the first instant after the target local day."""
    return datetime.combine(
        target_date + timedelta(days=1),
        time.min,
        tzinfo=ZoneInfo(timezone),
    ).astimezone(UTC)


def audit_timing(
    *,
    run_id: int,
    as_of: datetime,
    data_cutoff: date,
    target_date: date,
    config: dict[str, object],
    station_timezones: tuple[str, ...],
    market_quote_times: tuple[datetime, ...] = (),
    shadow_quote_times: tuple[datetime, ...] = (),
) -> tuple[Violation, ...]:
    """Return timing violations for one persisted prediction run."""
    violations: list[Violation] = []
    if data_cutoff >= target_date:
        violations.append(
            Violation(
                "data_cutoff_not_before_target",
                run_id,
                f"data_cutoff={data_cutoff} target={target_date}",
            ),
        )
    if data_cutoff > as_of.astimezone(UTC).date():
        violations.append(
            Violation(
                "data_cutoff_after_as_of",
                run_id,
                f"data_cutoff={data_cutoff} as_of={as_of.isoformat()}",
            ),
        )

    config_as_of = config.get("as_of")
    if config_as_of is not None:
        try:
            parsed = datetime.fromisoformat(str(config_as_of).replace("Z", "+00:00"))
        except ValueError:
            violations.append(
                Violation("config_as_of_invalid", run_id, str(config_as_of)),
            )
        else:
            if parsed.tzinfo is None:
                violations.append(
                    Violation("config_as_of_naive", run_id, str(config_as_of)),
                )
            elif parsed.astimezone(UTC) != as_of.astimezone(UTC):
                violations.append(
                    Violation(
                        "config_as_of_mismatch",
                        run_id,
                        f"config={parsed.isoformat()} column={as_of.isoformat()}",
                    ),
                )

    config_cutoff = config.get("data_cutoff")
    if config_cutoff is not None:
        try:
            parsed_cutoff = date.fromisoformat(str(config_cutoff))
        except ValueError:
            violations.append(
                Violation("config_data_cutoff_invalid", run_id, str(config_cutoff)),
            )
        else:
            if parsed_cutoff != data_cutoff:
                violations.append(
                    Violation(
                        "config_data_cutoff_mismatch",
                        run_id,
                        f"config={parsed_cutoff} column={data_cutoff}",
                    ),
                )

    if config.get("mode") == "nowcast":
        raw_cutoff_hour = config.get("cutoff_hour")
        if raw_cutoff_hour is None:
            violations.append(Violation("nowcast_missing_cutoff_hour", run_id, "config"))
        else:
            try:
                cutoff_hour = int(raw_cutoff_hour)
            except (TypeError, ValueError):
                violations.append(
                    Violation("nowcast_invalid_cutoff_hour", run_id, str(raw_cutoff_hour)),
                )
            else:
                for timezone in sorted(set(station_timezones)):
                    cutoff = datetime.combine(
                        target_date,
                        time(hour=cutoff_hour),
                        tzinfo=ZoneInfo(timezone),
                    ).astimezone(UTC)
                    if as_of < cutoff:
                        violations.append(
                            Violation(
                                "nowcast_before_cutoff",
                                run_id,
                                f"station_tz={timezone} as_of={as_of.isoformat()} "
                                f"cutoff={cutoff.isoformat()}",
                            ),
                        )

    for timezone in sorted(set(station_timezones)):
        end = target_day_end_utc(target_date, timezone)
        if as_of >= end:
            violations.append(
                Violation(
                    "prediction_after_target_day",
                    run_id,
                    f"station_tz={timezone} as_of={as_of.isoformat()} end={end.isoformat()}",
                ),
            )

    for observed_at in market_quote_times:
        if observed_at > as_of:
            violations.append(
                Violation(
                    "future_market_quote",
                    run_id,
                    f"observed_at={observed_at.isoformat()} as_of={as_of.isoformat()}",
                ),
            )
    for observed_at in shadow_quote_times:
        if observed_at > as_of:
            violations.append(
                Violation(
                    "future_shadow_quote",
                    run_id,
                    f"observed_at={observed_at.isoformat()} as_of={as_of.isoformat()}",
                ),
            )
    return tuple(violations)


def scan_persisted_runs(store: PostgresStore) -> tuple[int, int, tuple[Violation, ...]]:
    runs = store.conn.execute(
        """
        SELECT run_id, as_of, data_cutoff, target_date, config
        FROM prediction_runs
        ORDER BY run_id
        """,
    ).fetchall()

    stations: dict[int, set[str]] = defaultdict(set)
    quotes: dict[int, list[datetime]] = defaultdict(list)
    for run_id, station_id, observed_at in store.conn.execute(
        """
        SELECT bp.run_id, bp.station_id, bp.market_price_observed_at
        FROM bracket_predictions bp
        WHERE bp.market_price_observed_at IS NOT NULL
        """,
    ).fetchall():
        stations[int(run_id)].add(str(station_id))
        quotes[int(run_id)].append(observed_at)
    for run_id, station_id in store.conn.execute(
        """
        SELECT DISTINCT run_id, station_id
        FROM bracket_predictions
        """,
    ).fetchall():
        stations[int(run_id)].add(str(station_id))

    shadow: dict[int, list[datetime]] = defaultdict(list)
    for run_id, observed_at in store.conn.execute(
        "SELECT run_id, book_observed_at FROM shadow_decisions",
    ).fetchall():
        shadow[int(run_id)].append(observed_at)

    violations: list[Violation] = []
    for run_id, as_of, data_cutoff, target_date, config in runs:
        resolved_id = int(run_id)
        timezones: list[str] = []
        for station_id in sorted(stations.get(resolved_id, set())):
            station = get_station_by_id(station_id)
            if station is not None:
                timezones.append(station.timezone)
        violations.extend(
            audit_timing(
                run_id=resolved_id,
                as_of=as_of,
                data_cutoff=data_cutoff,
                target_date=target_date,
                config=dict(config),
                station_timezones=tuple(timezones),
                market_quote_times=tuple(quotes.get(resolved_id, ())),
                shadow_quote_times=tuple(shadow.get(resolved_id, ())),
            ),
        )
    bracket_count = store.conn.execute(
        "SELECT count(*) FROM bracket_predictions",
    ).fetchone()[0]
    return len(runs), int(bracket_count), tuple(violations)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    args = parser.parse_args()

    with PostgresStore(args.dsn) as store:
        runs, brackets, violations = scan_persisted_runs(store)

    by_check: dict[str, int] = defaultdict(int)
    for violation in violations:
        by_check[violation.check] += 1
    report = {
        "runs": runs,
        "bracket_predictions": brackets,
        "violations": len(violations),
        "by_check": dict(sorted(by_check.items())),
        "examples": [
            {
                "check": violation.check,
                "run_id": violation.run_id,
                "detail": violation.detail,
            }
            for violation in violations[:20]
        ],
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"runs={runs} bracket_predictions={brackets} "
            f"violations={len(violations)} checks={report['by_check']}",
        )
        for violation in violations[:20]:
            print(
                f"  {violation.check} run={violation.run_id} {violation.detail}",
            )
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
