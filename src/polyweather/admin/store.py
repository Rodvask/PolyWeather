"""Read-only queries for the admin dashboard."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

from polyweather.admin.charts import bar_chart, line_chart
from polyweather.ops.health import (
    DEFAULT_THRESHOLDS,
    HealthRow,
    evaluate_health,
)

CORE_TABLES = (
    "event_snapshots",
    "market_snapshots",
    "book_snapshots",
    "metar_reports",
    "price_history",
    "forecast_runs",
    "forecast_values",
    "previous_daily_forecasts",
    "settlement_labels",
    "quote_ticks",
    "trade_ticks",
    "prediction_runs",
    "bracket_predictions",
    "shadow_decisions",
    "model_versions",
)

# One BUY per event: a realized decision wins over an open duplicate, then the
# earliest decision. Keep this aligned with PostgresStore.shadow_portfolio().
_SHADOW_CHOSEN_CTE = """
    WITH candidates AS (
        SELECT
            d.decision_id,
            r.target_date,
            r.model,
            r.model_version,
            d.station_id,
            d.statistic,
            d.event_id,
            d.bracket_label,
            d.side,
            d.outcome,
            d.fill_shares,
            d.fill_average_price,
            d.fill_notional,
            d.fill_fee,
            d.pnl,
            d.best_ask,
            d.probability_lcb,
            d.net_edge,
            d.book_observed_at,
            d.created_at,
            d.settled_at,
            coalesce(
                d.event_id,
                d.station_id || '|' || d.statistic || '|' || r.target_date::text
            ) AS event_key,
            CASE
                WHEN d.settled_at IS NOT NULL
                 AND d.pnl IS NOT NULL
                THEN 1 ELSE 0
            END AS realized
        FROM shadow_decisions d
        JOIN prediction_runs r ON r.run_id = d.run_id
        WHERE d.decision = 'BUY'
    ),
    chosen AS (
        SELECT DISTINCT ON (event_key)
            *
        FROM candidates
        ORDER BY event_key, realized DESC, decision_id
    )
"""


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _age(now: datetime, value: datetime | None) -> float | None:
    value = _utc(value)
    if value is None:
        return None
    return (now - value).total_seconds()


def _choose_tone(severity: str) -> str:
    return severity if severity in {"critical", "warning", "ok"} else "warning"


class AdminStore:
    def __init__(self, conn: Connection[dict[str, Any]]) -> None:
        self.conn = conn
        self.conn.row_factory = dict_row

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return list(self.conn.execute(sql, params).fetchall())

    def _one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def counts(self) -> dict[str, int]:
        columns = ", ".join(f"(SELECT count(*) FROM {table}) AS {table}" for table in CORE_TABLES)
        row = self._one(f"SELECT {columns}")
        return {name: int(row[name]) for name in CORE_TABLES} if row else {}

    def health(self, now: datetime) -> dict[str, Any]:
        rows = self._rows(
            "SELECT source, status, last_ts, lag_s, updated_at FROM data_health ORDER BY source",
        )
        health_rows = [
            HealthRow(
                source=str(row["source"]),
                status=str(row["status"]),
                last_ts=_utc(row["last_ts"]),
            )
            for row in rows
        ]
        issues = evaluate_health(health_rows, now=now)
        issues_by_source = {issue.source: issue for issue in issues}
        items = []
        seen = set()
        for row in rows:
            source = str(row["source"])
            seen.add(source)
            threshold = DEFAULT_THRESHOLDS.get(source)
            issue = issues_by_source.get(source)
            severity = issue.severity if issue else "ok"
            items.append(
                {
                    "source": source,
                    "status": str(row["status"]),
                    "last_ts": _utc(row["last_ts"]),
                    "age_s": _age(now, row["last_ts"]),
                    "max_age_s": threshold.max_age_s if threshold else None,
                    "optional": threshold.optional if threshold else False,
                    "description": threshold.description if threshold else "",
                    "issue": issue.message if issue else None,
                    "severity": severity,
                    "tone": _choose_tone(severity),
                },
            )
        for source, threshold in DEFAULT_THRESHOLDS.items():
            if source in seen or threshold.optional:
                continue
            items.append(
                {
                    "source": source,
                    "status": "missing",
                    "last_ts": None,
                    "age_s": None,
                    "max_age_s": threshold.max_age_s,
                    "optional": False,
                    "description": threshold.description,
                    "issue": "no data_health row",
                    "severity": threshold.severity,
                    "tone": _choose_tone(threshold.severity),
                },
            )
        items.sort(
            key=lambda item: (
                {"critical": 0, "warning": 1, "ok": 2}.get(item["severity"], 3),
                item["source"],
            )
        )
        counts = {"critical": 0, "warning": 0, "ok": 0}
        for item in items:
            counts[item["severity"]] = counts.get(item["severity"], 0) + 1
        return {"items": items, "counts": counts, "healthy": counts["critical"] == 0}

    def champions(self) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT model_version, model_family, created_at, data_cutoff, config,
                   artifact_path, artifact_sha256, status
            FROM model_versions
            WHERE status = 'champion'
            ORDER BY model_family, (config->>'lead_days')::int
            """,
        )

    def nowcast_artifacts(self, limit: int = 5) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT model_version, model_family, created_at, data_cutoff, config,
                   artifact_path, artifact_sha256, status
            FROM model_versions
            WHERE model_family = 'metar_nowcast_empirical_residual'
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )

    def latest(self) -> dict[str, Any]:
        row = self._one(
            """
            SELECT
              (SELECT max(observed_at) FROM quote_ticks) AS quote,
              (SELECT max(observed_at) FROM book_snapshots) AS book,
              (SELECT max(computed_at) FROM settlement_labels) AS label,
              (SELECT max(as_of) FROM prediction_runs) AS prediction,
              (SELECT max(fetched_at) FROM forecast_runs) AS forecast,
              (SELECT max(created_at) FROM shadow_decisions) AS decision,
              (SELECT max(created_at) FROM model_versions) AS model
            """,
        )
        return row or {}

    def hourly_activity(self, now: datetime, hours: int = 24) -> dict[str, Any]:
        start = (now - timedelta(hours=hours - 1)).replace(minute=0, second=0, microsecond=0)
        quotes = self._rows(
            """
            SELECT date_trunc('hour', observed_at) AS hour, count(*) AS n
            FROM quote_ticks
            WHERE observed_at >= %s
            GROUP BY 1
            ORDER BY 1
            """,
            (start,),
        )
        books = self._rows(
            """
            SELECT date_trunc('hour', observed_at) AS hour, count(*) AS n
            FROM book_snapshots
            WHERE observed_at >= %s
            GROUP BY 1
            ORDER BY 1
            """,
            (start,),
        )
        qmap = {_utc(row["hour"]): int(row["n"]) for row in quotes}
        bmap = {_utc(row["hour"]): int(row["n"]) for row in books}
        points = []
        for offset in range(hours):
            hour = start + timedelta(hours=offset)
            points.append((hour, qmap.get(hour, 0), bmap.get(hour, 0)))
        return {
            "points": points,
            "quote_chart": line_chart((hour, q) for hour, q, _ in points),
            "book_chart": line_chart((hour, b) for hour, _, b in points),
            "quote_total": sum(q for _, q, _ in points),
            "book_total": sum(b for _, _, b in points),
        }

    def recent_runs(self, limit: int = 8) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT r.run_id, r.as_of, r.target_date, r.model, r.model_version,
                   r.lead_days, r.data_cutoff,
                   count(p.prediction_id) AS brackets,
                   count(DISTINCT p.station_id) AS stations,
                   max(p.edge_lcb) AS best_edge
            FROM prediction_runs r
            LEFT JOIN bracket_predictions p ON p.run_id = r.run_id
            WHERE r.as_of >= now() - interval '7 days'
            GROUP BY r.run_id, r.as_of, r.target_date, r.model, r.model_version,
                     r.lead_days, r.data_cutoff
            ORDER BY r.as_of DESC
            LIMIT %s
            """,
            (limit,),
        )

    def recent_decisions(self, limit: int = 8) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT d.decision_id, d.decision, d.side, d.station_id, d.statistic,
                   d.bracket_label, d.probability_lcb, d.best_ask, d.net_edge,
                   d.fill_shares, d.fill_average_price, d.fill_notional,
                   d.fill_fee, d.pnl, d.outcome, d.created_at, d.settled_at,
                   r.target_date, r.model, r.model_version
            FROM shadow_decisions d
            JOIN prediction_runs r ON r.run_id = d.run_id
            ORDER BY d.decision_id DESC
            LIMIT %s
            """,
            (limit,),
        )

    def paper_summary(self) -> dict[str, Any]:
        row = (
            self._one(
                _SHADOW_CHOSEN_CTE
                + """
            SELECT
              (SELECT count(*) FROM shadow_decisions) AS total,
              count(*) AS buys,
              count(*) FILTER (WHERE outcome IS NULL) AS open_buys,
              count(*) FILTER (WHERE outcome IS NOT NULL) AS settled_buys,
              count(*) FILTER (WHERE outcome IS TRUE) AS wins,
              count(*) FILTER (WHERE outcome IS FALSE) AS losses,
              coalesce(sum(fill_notional), 0) AS cost,
              coalesce(sum(fill_fee), 0) AS fees,
              coalesce(sum(pnl), 0) AS pnl,
              coalesce(
                sum(fill_notional) FILTER (WHERE outcome IS NULL),
                0
              ) AS open_notional
            FROM chosen
            """,
            )
            or {}
        )
        settled = int(row.get("settled_buys") or 0)
        wins = int(row.get("wins") or 0)
        row["win_rate"] = wins / settled if settled else None
        return row

    def open_positions(self) -> list[dict[str, Any]]:
        return self._rows(
            _SHADOW_CHOSEN_CTE
            + """
            SELECT decision_id, side, station_id, statistic, bracket_label,
                   fill_shares, fill_average_price, fill_notional,
                   net_edge, book_observed_at,
                   target_date, model_version
            FROM chosen
            WHERE realized = 0 AND outcome IS NULL
            ORDER BY target_date, station_id, statistic
            LIMIT 60
            """,
        )

    def daily_pnl(self, limit: int = 14) -> dict[str, Any]:
        rows = self._rows(
            _SHADOW_CHOSEN_CTE
            + """
            SELECT date_trunc('day', settled_at) AS day, sum(pnl) AS pnl, count(*) AS n
            FROM chosen
            WHERE realized = 1 AND pnl IS NOT NULL AND settled_at IS NOT NULL
            GROUP BY 1
            ORDER BY 1 DESC
            LIMIT %s
            """,
            (limit,),
        )
        rows = list(reversed(rows))
        points = [(_utc(row["day"]), float(row["pnl"] or 0)) for row in rows]
        return {"points": points, "chart": bar_chart(points)}

    def paper_by_station(self) -> list[dict[str, Any]]:
        return self._rows(
            _SHADOW_CHOSEN_CTE
            + """
            SELECT station_id, count(*) AS buys,
                   count(*) FILTER (WHERE outcome IS NOT NULL) AS settled,
                   count(*) FILTER (WHERE outcome IS TRUE) AS wins,
                   coalesce(sum(pnl), 0) AS pnl
            FROM chosen
            GROUP BY station_id
            ORDER BY pnl DESC, station_id
            """,
        )

    def model_mix(self, limit: int = 12) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT model, model_version, count(*) AS runs,
                   max(as_of) AS last_run, min(target_date) AS first_target,
                   max(target_date) AS last_target
            FROM prediction_runs
            WHERE as_of >= now() - interval '7 days'
            GROUP BY model, model_version
            ORDER BY last_run DESC
            LIMIT %s
            """,
            (limit,),
        )

    def evaluations(self, limit: int = 8) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT evaluation_id, model_version, window_start, window_end,
                   n_ladders, n_brackets, brier, logloss, top1, is_best,
                   promote, current_champion, reason, evaluated_at
            FROM model_evaluations
            ORDER BY evaluated_at DESC
            LIMIT %s
            """,
            (limit,),
        )

    def promotions(self, limit: int = 8) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT promotion_id, action, model_version, previous_version,
                   reason, scores, created_at
            FROM model_promotions
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )

    def recent_versions(self, limit: int = 12) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT model_version, model_family, created_at, data_cutoff, status,
                   artifact_sha256, (config->>'lead_days')::int AS lead_days
            FROM model_versions
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )

    def recent_labels(self, limit: int = 16) -> list[dict[str, Any]]:
        return self._rows(
            """
            SELECT station_id, statistic, count(*) AS labels,
                   min(date_local) AS first_target,
                   max(date_local) AS last_target,
                   max(computed_at) AS latest_resolve
            FROM settlement_labels
            GROUP BY station_id, statistic
            ORDER BY last_target DESC, station_id, statistic
            LIMIT %s
            """,
            (limit,),
        )

    def latest_drift(self) -> dict[str, Any] | None:
        return self._one(
            """
            SELECT report_id, generated_at, start_date, end_date, complete, summary
            FROM drift_reports
            ORDER BY end_date DESC, generated_at DESC
            LIMIT 1
            """,
        )

    def scheduler_health(self) -> dict[str, Any]:
        rows = self._rows(
            """
            SELECT source, status, last_ts, updated_at
            FROM data_health
            WHERE source IN ('shadow_scheduler', 'nowcast_scheduler', 'challenger_weekly')
            ORDER BY source
            """,
        )
        return {str(row["source"]): row for row in rows}

    def overview(self, now: datetime) -> dict[str, Any]:
        health = self.health(now)
        activity = self.hourly_activity(now)
        paper = self.paper_summary()
        counts = self.counts()
        latest = self.latest()
        recent_runs = self.recent_runs(6)
        recent_decisions = self.recent_decisions(6)
        champions = self.champions()
        nowcasts = self.nowcast_artifacts(1)
        predictions_24h = self._one(
            "SELECT count(*) AS n FROM prediction_runs WHERE as_of >= now() - interval '24 hours'",
        ) or {"n": 0}
        decisions_24h = self._one(
            "SELECT count(*) AS n FROM shadow_decisions "
            "WHERE created_at >= now() - interval '24 hours'",
        ) or {"n": 0}
        return {
            "health": health,
            "activity": activity,
            "paper": paper,
            "counts": counts,
            "latest": latest,
            "recent_runs": recent_runs,
            "recent_decisions": recent_decisions,
            "champions": champions,
            "nowcasts": nowcasts,
            "predictions_24h": int(predictions_24h["n"]),
            "decisions_24h": int(decisions_24h["n"]),
        }

    def models(self, now: datetime) -> dict[str, Any]:
        champions = self.champions()
        nowcasts = self.nowcast_artifacts(8)
        mix = self.model_mix(12)
        versions = self.recent_versions(16)
        evaluations = self.evaluations(8)
        promotions = self.promotions(8)
        nowcast_age = _age(now, nowcasts[0]["created_at"]) if nowcasts else None
        return {
            "champions": champions,
            "nowcasts": nowcasts,
            "nowcast_age": nowcast_age,
            "mix": mix,
            "versions": versions,
            "evaluations": evaluations,
            "promotions": promotions,
        }

    def paper(self, now: datetime) -> dict[str, Any]:
        return {
            "summary": self.paper_summary(),
            "decisions": self.recent_decisions(40),
            "open_positions": self.open_positions(),
            "by_station": self.paper_by_station(),
            "pnl": self.daily_pnl(14),
            "now": now,
        }

    def data(self, now: datetime) -> dict[str, Any]:
        return {
            "health": self.health(now),
            "counts": self.counts(),
            "latest": self.latest(),
            "labels": self.recent_labels(16),
        }

    def ops(self, now: datetime) -> dict[str, Any]:
        health = self.health(now)
        champions = self.champions()
        nowcasts = self.nowcast_artifacts(1)
        latest = self.latest()
        versions = self.recent_versions(1)
        drift = self.latest_drift()
        schedulers = self.scheduler_health()
        nowcast_age = _age(now, nowcasts[0]["created_at"]) if nowcasts else None
        refresh_age = _age(now, versions[0]["created_at"]) if versions else None
        refresh_ok = refresh_age is not None and refresh_age <= 36 * 3600
        nowcast_ok = nowcast_age is not None and nowcast_age <= 7 * 86_400
        checks = [
            {
                "label": "Paper-only execution",
                "state": "ok",
                "detail": "No live order path is enabled; shadow fills only.",
            },
            {
                "label": "Daily baseline/ensemble refresh",
                "state": "ok" if refresh_ok else "warning",
                "detail": (
                    "Latest artifact is recent."
                    if refresh_ok
                    else "No recent model artifact; inspect the daily scheduler."
                ),
            },
            {
                "label": "Primary nowcast artifact",
                "state": "ok" if nowcast_ok else "warning",
                "detail": (
                    "Registered nowcast@15 artifact is within the 7-day freshness target."
                    if nowcast_ok
                    else (
                        "The primary nowcast artifact is old or missing; inspect the daily refresh."
                    )
                ),
            },
            {
                "label": "Champion promotion",
                "state": "ok" if champions else "warning",
                "detail": (
                    "A champion is registered for the active routes."
                    if champions
                    else "No champion is registered; inference uses the fresh ensemble bundle."
                ),
            },
            {
                "label": "Portfolio risk gate",
                "state": "warning",
                "detail": (
                    "RiskLimits exists but is only wired to manual preflight, not the shadow loop."
                ),
            },
            {
                "label": "Live execution",
                "state": "warning",
                "detail": (
                    "Disabled by design; no CLOB execution adapter or redemption path is active."
                ),
            },
        ]
        return {
            "health": health,
            "champions": champions,
            "nowcasts": nowcasts,
            "latest": latest,
            "drift": drift,
            "schedulers": schedulers,
            "nowcast_age": nowcast_age,
            "refresh_age": refresh_age,
            "checks": checks,
        }
