#!/usr/bin/env python
"""Render a static operations dashboard from Postgres.

The dashboard is deliberately read-only and self-contained: no JavaScript, no
external assets, and no live collector calls. It combines:

- health rows and real current age (``now - last_ts``, not ``lag_s``);
- table-level coverage for the core datasets;
- quote/book reception gaps for the requested window.

Example:
    .venv/bin/python scripts/ops_dashboard.py --hours 24
"""

from __future__ import annotations

import argparse
import html
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from polyweather.ops.gaps import gaps, summary
from polyweather.ops.health import (
    DEFAULT_THRESHOLDS,
    HealthRow,
    HealthThreshold,
    evaluate_health,
    has_critical,
)
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_OUTPUT = Path("artifacts/dashboard/latest.html")


def _age(now: datetime, value: datetime | None) -> float | None:
    if value is None:
        return None
    return (now - value).total_seconds()


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    sign = "-" if seconds < 0 else ""
    value = abs(seconds)
    if value < 60:
        return f"{sign}{value:.1f}s"
    if value < 3600:
        return f"{sign}{value / 60:.1f}m"
    if value < 86_400:
        return f"{sign}{value / 3600:.1f}h"
    return f"{sign}{value / 86_400:.1f}d"


def _table_counts(store: PostgresStore) -> dict[str, int]:
    counts = store.counts()
    counts.update(
        {
            "prediction_runs": int(
                store.conn.execute("SELECT count(*) FROM prediction_runs").fetchone()[0],
            ),
            "bracket_predictions": int(
                store.conn.execute("SELECT count(*) FROM bracket_predictions").fetchone()[0],
            ),
            "model_versions": int(
                store.conn.execute("SELECT count(*) FROM model_versions").fetchone()[0],
            ),
        },
    )
    return counts


def _missing_source_health(source: str, threshold: HealthThreshold) -> dict[str, Any]:
    return {
        "source": source,
        "status": "missing",
        "last_ts": None,
        "age_s": None,
        "max_age_s": threshold.max_age_s,
        "optional": threshold.optional,
        "issue": "no data_health row",
        "severity": threshold.severity,
    }


def _gap_summary(
    store: PostgresStore,
    *,
    table: str,
    time_column: str,
    start: datetime,
    end: datetime,
    warmup_minutes: float,
    extra_where: str = "",
) -> dict[str, Any]:
    rows = store.conn.execute(
        f"""
        SELECT {time_column}
        FROM {table}
        WHERE {time_column} >= %s AND {time_column} <= %s {extra_where}
        """,
        (start, end),
    ).fetchall()
    values = [row[0] for row in rows if row[0] is not None]
    result = summary(gaps(values, warmup_minutes=warmup_minutes))
    result["rows"] = len(rows)
    return result


def build_report(
    store: PostgresStore,
    *,
    start: datetime,
    end: datetime,
    warmup_minutes: float = 10.0,
) -> dict[str, Any]:
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start and end must be timezone-aware")
    if start >= end:
        raise ValueError("start must be before end")
    if warmup_minutes < 0:
        raise ValueError("warmup_minutes must be non-negative")

    now = datetime.now(UTC)
    rows = [
        HealthRow(source=str(source), status=str(status), last_ts=last_ts)
        for source, status, last_ts in store.conn.execute(
            "SELECT source, status, last_ts FROM data_health ORDER BY source",
        ).fetchall()
    ]
    issues = evaluate_health(rows, now=now)
    issues_by_source = {issue.source: issue for issue in issues}
    health = []
    for row in rows:
        threshold = DEFAULT_THRESHOLDS.get(row.source)
        issue = issues_by_source.get(row.source)
        health.append(
            {
                "source": row.source,
                "status": row.status,
                "last_ts": row.last_ts.isoformat() if row.last_ts else None,
                "age_s": _age(now, row.last_ts),
                "max_age_s": threshold.max_age_s if threshold else None,
                "optional": threshold.optional if threshold else False,
                "issue": issue.message if issue else None,
                "severity": issue.severity if issue else "ok",
            },
        )
    present = {item["source"] for item in health}
    for source, threshold in DEFAULT_THRESHOLDS.items():
        if source in present or threshold.optional:
            continue
        health.append(_missing_source_health(source, threshold))
    health.sort(key=lambda item: (item["source"], item["severity"]))
    severity_counts = {"critical": 0, "warning": 0, "ok": 0}
    for item in health:
        severity_counts[item["severity"]] += 1

    latest = store.conn.execute(
        """
        SELECT
          (SELECT max(observed_at) FROM quote_ticks),
          (SELECT max(observed_at) FROM book_snapshots),
          (SELECT max(computed_at) FROM settlement_labels),
          (SELECT max(as_of) FROM prediction_runs),
          (SELECT max(fetched_at) FROM forecast_runs)
        """,
    ).fetchone()

    return {
        "generated_at": now.isoformat(),
        "window": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "hours": (end - start).total_seconds() / 3600,
            "warmup_minutes": warmup_minutes,
        },
        "summary": {
            "healthy": not has_critical(issues),
            **severity_counts,
        },
        "health": health,
        "coverage": _table_counts(store),
        "latest": {
            "quote": latest[0].isoformat() if latest[0] else None,
            "book": latest[1].isoformat() if latest[1] else None,
            "label": latest[2].isoformat() if latest[2] else None,
            "prediction": latest[3].isoformat() if latest[3] else None,
            "forecast": latest[4].isoformat() if latest[4] else None,
        },
        "gaps": {
            "quotes": _gap_summary(
                store,
                table="quote_ticks",
                time_column="observed_at",
                start=start,
                end=end,
                warmup_minutes=warmup_minutes,
            ),
            "quote_receipts": _gap_summary(
                store,
                table="quote_ticks",
                time_column="received_at",
                start=start,
                end=end,
                warmup_minutes=warmup_minutes,
            ),
            "books": _gap_summary(
                store,
                table="book_snapshots",
                time_column="observed_at",
                start=start,
                end=end,
                warmup_minutes=warmup_minutes,
            ),
            "book_inserts": _gap_summary(
                store,
                table="book_snapshots",
                time_column="created_at",
                start=start,
                end=end,
                warmup_minutes=warmup_minutes,
            ),
        },
    }


def _status_class(severity: str) -> str:
    return severity if severity in {"critical", "warning", "ok"} else "warning"


def _cell(value: object) -> str:
    return html.escape("—" if value is None else str(value))


def _render_gap_row(name: str, summary: dict[str, Any]) -> str:
    return (
        "<tr>"
        f"<td>{_cell(name)}</td>"
        f"<td>{summary['rows']}</td>"
        f"<td>{summary['n_gaps']}</td>"
        f"<td>{summary['p50_s']:.2f}s</td>"
        f"<td>{summary['p95_s']:.2f}s</td>"
        f"<td>{summary['p99_s']:.2f}s</td>"
        f"<td>{summary['max_s']:.2f}s</td>"
        f"<td>{summary['gt_120s']}</td>"
        "</tr>"
    )


def render_html(report: dict[str, Any]) -> str:
    summary = report["summary"]
    if summary["critical"]:
        status_class, status_text = "critical", "critical"
    elif summary["warning"]:
        status_class, status_text = "warning", "degraded"
    else:
        status_class, status_text = "ok", "healthy"
    health_rows = "".join(
        "<tr>"
        f"<td>{_cell(item['source'])}</td>"
        f"<td><span class=\"pill {_status_class(item['severity'])}\">"
        f"{_cell(item['severity'])}</span></td>"
        f"<td>{_cell(item['status'])}</td>"
        f"<td>{_cell(item['last_ts'])}</td>"
        f"<td>{_duration(item['age_s'])}</td>"
        f"<td>{_duration(item['max_age_s'])}</td>"
        f"<td>{_cell(item['issue'])}</td>"
        "</tr>"
        for item in report["health"]
    )
    coverage_rows = "".join(
        f"<tr><td>{_cell(name)}</td><td>{count:,}</td></tr>"
        for name, count in sorted(report["coverage"].items())
    )
    gap_rows = "".join(
        _render_gap_row(name, summary)
        for name, summary in report["gaps"].items()
    )
    latest_rows = "".join(
        f"<tr><td>{_cell(name)}</td><td>{_cell(value)}</td></tr>"
        for name, value in report["latest"].items()
    )
    window = report["window"]
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PolyWeather Ops</title>
<style>
:root {{ color-scheme: light dark; --border: #d0d7de; --muted: #57606a; --surface: #f6f8fa; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --border: #30363d; --muted: #8b949e; --surface: #161b22; }}
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 24px; font: 14px/1.45 system-ui, sans-serif; }}
header {{ display: flex; flex-wrap: wrap; align-items: baseline; gap: 12px; margin-bottom: 20px; }}
h1 {{ margin: 0; font-size: 22px; }}
h2 {{ margin: 0 0 10px; font-size: 16px; }}
p {{ margin: 0; color: var(--muted); }}
.cards {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 12px;
  margin-bottom: 20px;
}}
.card {{ border: 1px solid var(--border); border-radius: 8px; padding: 12px; }}
.card b {{ display: block; font-size: 24px; }}
.card span {{ color: var(--muted); }}
section {{ margin-bottom: 24px; }}
table {{ width: 100%; border-collapse: collapse; }}
th, td {{
  border-bottom: 1px solid var(--border);
  padding: 7px 8px;
  text-align: left;
  vertical-align: top;
}}
th {{ color: var(--muted); font-weight: 600; }}
.pill {{ display: inline-block; border-radius: 999px; padding: 1px 8px; font-size: 12px; }}
.pill.ok {{ background: #1f883d22; color: #1a7f37; }}
.pill.warning {{ background: #bf870022; color: #9a6700; }}
.pill.critical {{ background: #cf222e22; color: #cf222e; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 20px; }}
.scroll {{ overflow-x: auto; }}
</style>
</head>
<body>
<header>
  <h1>PolyWeather Ops</h1>
  <span class="pill {status_class}">{_cell(status_text)}</span>
  <p>generated {_cell(report['generated_at'])} ·
     window {_cell(window['start'])} → {_cell(window['end'])}</p>
</header>
<div class="cards">
  <div class="card"><b>{summary['critical']}</b><span>critical</span></div>
  <div class="card"><b>{summary['warning']}</b><span>warning</span></div>
  <div class="card"><b>{summary['ok']}</b><span>healthy sources</span></div>
  <div class="card"><b>{report['gaps']['quotes']['rows']:,}</b><span>quotes in window</span></div>
  <div class="card"><b>{report['gaps']['books']['rows']:,}</b><span>books in window</span></div>
  <div class="card">
    <b>{report['coverage'].get('bracket_predictions', 0):,}</b>
    <span>bracket predictions</span>
  </div>
</div>
<div class="grid">
<section>
<h2>Coverage</h2>
<div class="scroll"><table><thead><tr><th>table</th><th>rows</th></tr></thead>
<tbody>{coverage_rows}</tbody></table></div>
</section>
<section>
<h2>Latest data</h2>
<table><thead><tr><th>signal</th><th>timestamp (UTC)</th></tr></thead>
<tbody>{latest_rows}</tbody></table>
</section>
</div>
<section>
<h2>Health / lag</h2>
<div class="scroll"><table>
<thead><tr>
<th>source</th><th>severity</th><th>status</th><th>last timestamp</th>
<th>age</th><th>max age</th><th>issue</th>
</tr></thead>
<tbody>{health_rows}</tbody></table></div>
</section>
<section>
<h2>Reception gaps</h2>
<p>Warmup ignored: {window['warmup_minutes']:g} min.
Book inserts use REST polling, not WSS liveness.</p>
<div class="scroll"><table>
<thead><tr><th>series</th><th>rows</th><th>gaps</th><th>p50</th><th>p95</th><th>p99</th><th>max</th><th>&gt;120s</th></tr></thead>
<tbody>{gap_rows}</tbody></table></div>
</section>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--hours", type=float, default=24.0)
    parser.add_argument("--warmup-minutes", type=float, default=10.0)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="JSON path (default: next to --output with .json suffix)",
    )
    args = parser.parse_args()
    if args.hours <= 0:
        parser.error("--hours must be positive")
    if args.warmup_minutes < 0:
        parser.error("--warmup-minutes must be non-negative")
    end = datetime.now(UTC)
    start = end - timedelta(hours=args.hours)
    with PostgresStore(args.dsn) as store:
        report = build_report(
            store,
            start=start,
            end=end,
            warmup_minutes=args.warmup_minutes,
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_html(report), encoding="utf-8")
    json_out = args.json_out or args.output.with_suffix(".json")
    json_out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(f"dashboard={args.output} json={json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
