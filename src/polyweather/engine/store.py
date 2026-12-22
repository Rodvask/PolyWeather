"""Engine persistence: positions, orders, cycles and per-event state."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from polyweather.data.ensemble import EnsembleForecast
from polyweather.engine.model import ObservationRow
from polyweather.engine.skill import CLIP, Skill

# Clipped log loss of a probability column against the outcome, in SQL.
_LOSS_SQL = (
    "-ln(CASE WHEN outcome THEN greatest(least({col}, 1 - {clip}), {clip}) "
    "ELSE 1 - greatest(least({col}, 1 - {clip}), {clip}) END)"
)


@dataclass(slots=True)
class PositionRow:
    mode: str
    token_id: str
    event_id: str
    event_slug: str
    station_id: str
    city: str
    target_date: date
    market_id: str
    condition_id: str | None
    bracket_label: str
    side: str
    shares: float
    cost: float
    realized_pnl: float
    status: str
    opened_at: datetime
    updated_at: datetime
    closed_at: datetime | None = None
    mark_bid: float | None = None
    mark_at: datetime | None = None
    settle_value: float | None = None


_POSITION_COLUMNS = (
    "mode, token_id, event_id, event_slug, station_id, city, target_date, market_id, "
    "condition_id, bracket_label, side, shares, cost, realized_pnl, status, opened_at, "
    "updated_at, closed_at, mark_bid, mark_at, settle_value"
)


def _f(value: Any) -> float | None:
    return float(value) if value is not None else None


class EngineStore:
    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn

    def commit(self) -> None:
        self.conn.commit()

    def ensure_account(self, mode: str, bankroll: float) -> float:
        """Create the account on first run; later runs keep the original bankroll."""
        self.conn.execute(
            "INSERT INTO engine_accounts (mode, bankroll) VALUES (%s, %s) "
            "ON CONFLICT (mode) DO NOTHING",
            (mode, bankroll),
        )
        row = self.conn.execute(
            "SELECT bankroll FROM engine_accounts WHERE mode = %s", (mode,)
        ).fetchone()
        return float(row[0])

    def observations(self, icao: str, start: datetime, end: datetime) -> list[ObservationRow]:
        rows = self.conn.execute(
            """
            SELECT observed_at_utc, report_type, raw, temp_c
            FROM metar_reports
            WHERE station_icao = %s AND observed_at_utc >= %s AND observed_at_utc < %s
            ORDER BY observed_at_utc
            """,
            (icao, start, end),
        ).fetchall()
        return [ObservationRow(observed, kind, raw, temp) for observed, kind, raw, temp in rows]

    def positions(self, mode: str, *, statuses: Iterable[str] = ("open",)) -> list[PositionRow]:
        rows = self.conn.execute(
            f"SELECT {_POSITION_COLUMNS} FROM engine_positions "
            "WHERE mode = %s AND status = ANY(%s)",
            (mode, list(statuses)),
        ).fetchall()
        out: list[PositionRow] = []
        for row in rows:
            values = list(row)
            for index in (11, 12, 13, 18, 20):
                values[index] = _f(values[index])
            out.append(PositionRow(*values))
        return out

    def upsert_position(self, position: PositionRow) -> None:
        placeholders = ", ".join(["%s"] * 21)
        updates = ", ".join(
            f"{column} = EXCLUDED.{column}"
            for column in _POSITION_COLUMNS.replace(" ", "").split(",")[2:]
        )
        self.conn.execute(
            f"INSERT INTO engine_positions ({_POSITION_COLUMNS}) VALUES ({placeholders}) "
            f"ON CONFLICT (mode, token_id) DO UPDATE SET {updates}",
            (
                position.mode,
                position.token_id,
                position.event_id,
                position.event_slug,
                position.station_id,
                position.city,
                position.target_date,
                position.market_id,
                position.condition_id,
                position.bracket_label,
                position.side,
                position.shares,
                position.cost,
                position.realized_pnl,
                position.status,
                position.opened_at,
                position.updated_at,
                position.closed_at,
                position.mark_bid,
                position.mark_at,
                position.settle_value,
            ),
        )

    def realized_pnl(self, mode: str) -> float:
        row = self.conn.execute(
            "SELECT coalesce(sum(realized_pnl), 0) FROM engine_positions WHERE mode = %s",
            (mode,),
        ).fetchone()
        return float(row[0]) if row else 0.0

    def equity_at(self, mode: str, at: datetime) -> float | None:
        row = self.conn.execute(
            "SELECT equity FROM engine_cycles WHERE mode = %s AND started_at <= %s "
            "AND finished_at > started_at ORDER BY started_at DESC LIMIT 1",
            (mode, at),
        ).fetchone()
        return float(row[0]) if row else None

    def drop_unfinished_cycles(self, mode: str) -> int:
        """Remove placeholder rows left by cycles that crashed before finishing.

        A cycle row is inserted with zero balances when the cycle starts so
        orders can reference it; ``finish_cycle`` fills it in.
        """
        cursor = self.conn.execute(
            "DELETE FROM engine_cycles WHERE mode = %s AND finished_at = started_at",
            (mode,),
        )
        return cursor.rowcount

    def realized_for(self, mode: str, token_id: str) -> float:
        row = self.conn.execute(
            "SELECT realized_pnl FROM engine_positions WHERE mode = %s AND token_id = %s",
            (mode, token_id),
        ).fetchone()
        return float(row[0]) if row else 0.0

    def consensus_results(
        self, mode: str, *, since: datetime | None = None, limit: int | None = None
    ) -> list[float]:
        """Realized P&L of finished consensus positions, most recent first.

        ``limit=None`` returns every position closed since ``since``.
        """
        rows = self.conn.execute(
            """
            SELECT p.realized_pnl FROM engine_positions p
            WHERE p.mode = %s AND p.status IN ('closed', 'settled')
              AND p.closed_at >= COALESCE(%s, '-infinity'::timestamptz)
              AND EXISTS (
                SELECT 1 FROM engine_orders o
                WHERE o.mode = p.mode AND o.token_id = p.token_id AND o.action = 'BUY'
                  AND o.filled_shares > 0 AND o.reason LIKE 'consensus:%%'
              )
            ORDER BY p.closed_at DESC
            LIMIT %s
            """,
            (mode, since, limit),
        ).fetchall()
        return [float(row[0]) for row in rows]

    def consensus_bought_events(self, mode: str) -> frozenset[str]:
        """Events with at least one filled consensus BUY in this mode."""
        rows = self.conn.execute(
            """
            SELECT DISTINCT event_id FROM engine_orders
            WHERE mode = %s AND action = 'BUY' AND filled_shares > 0
              AND reason LIKE 'consensus:%%'
            """,
            (mode,),
        ).fetchall()
        return frozenset(row[0] for row in rows)

    def recent_sells(self, mode: str, since: datetime) -> frozenset[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT token_id FROM engine_orders WHERE mode = %s AND action = 'SELL' "
            "AND filled_shares > 0 AND created_at >= %s",
            (mode, since),
        ).fetchall()
        return frozenset(row[0] for row in rows)

    def last_buys(self, mode: str) -> dict[str, datetime]:
        """Latest filled BUY per event, for events with open positions."""
        rows = self.conn.execute(
            """
            SELECT o.event_id, max(o.created_at)
            FROM engine_orders o
            JOIN engine_positions p ON p.mode = o.mode AND p.event_id = o.event_id
            WHERE o.mode = %s AND o.action = 'BUY' AND o.filled_shares > 0
              AND p.status = 'open'
            GROUP BY o.event_id
            """,
            (mode,),
        ).fetchall()
        return {event_id: at for event_id, at in rows}

    def insert_cycle(self, mode: str, started_at: datetime) -> int:
        row = self.conn.execute(
            """
            INSERT INTO engine_cycles (mode, started_at, finished_at, events, candidates,
                orders, halted, cash, exposure, mark_value, equity)
            VALUES (%s, %s, %s, 0, 0, 0, false, 0, 0, 0, 0)
            RETURNING cycle_id
            """,
            (mode, started_at, started_at),
        ).fetchone()
        return int(row[0])

    def finish_cycle(
        self,
        cycle_id: int,
        *,
        finished_at: datetime,
        events: int,
        candidates: int,
        orders: int,
        halted: bool,
        cash: float,
        exposure: float,
        mark_value: float,
        errors: list[str],
        config: dict[str, Any],
        skill: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """
            UPDATE engine_cycles SET finished_at = %s, events = %s, candidates = %s,
                orders = %s, halted = %s, cash = %s, exposure = %s, mark_value = %s,
                equity = %s, errors = %s, config = %s, skill = %s
            WHERE cycle_id = %s
            """,
            (
                finished_at,
                events,
                candidates,
                orders,
                halted,
                cash,
                exposure,
                mark_value,
                cash + mark_value,
                Jsonb(errors),
                Jsonb(config),
                Jsonb(skill) if skill is not None else None,
                cycle_id,
            ),
        )

    def insert_order(self, row: dict[str, Any]) -> None:
        row = {**row, "detail": Jsonb(row.get("detail") or {})}
        columns = ", ".join(row)
        placeholders = ", ".join(f"%({key})s" for key in row)
        self.conn.execute(
            f"INSERT INTO engine_orders ({columns}) VALUES ({placeholders})", row
        )

    def upsert_event_state(self, row: dict[str, Any]) -> None:
        row = {**row, "brackets": Jsonb(row["brackets"])}
        columns = ", ".join(row)
        placeholders = ", ".join(f"%({key})s" for key in row)
        updates = ", ".join(f"{key} = EXCLUDED.{key}" for key in row if key != "event_id")
        self.conn.execute(
            f"INSERT INTO engine_event_state ({columns}) VALUES ({placeholders}) "
            f"ON CONFLICT (event_id) DO UPDATE SET {updates}",
            row,
        )

    def prune_event_state(self, before: date) -> None:
        self.conn.execute("DELETE FROM engine_event_state WHERE target_date < %s", (before,))

    def record_predictions(self, rows: list[dict[str, Any]]) -> None:
        """One row per bracket and sample slot; a slot already recorded is kept."""
        if not rows:
            return
        with self.conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO engine_predictions
                    (market_id, slot, event_id, target_date, p, market_p, tradable,
                     yes_ask, no_ask, p_lcb, p_ucb, analog_p, forecast_p)
                VALUES (%(market_id)s, %(slot)s, %(event_id)s, %(target_date)s, %(p)s,
                        %(market_p)s, %(tradable)s, %(yes_ask)s, %(no_ask)s,
                        %(p_lcb)s, %(p_ucb)s, %(analog_p)s, %(forecast_p)s)
                ON CONFLICT (market_id, slot) DO NOTHING
                """,
                [{"yes_ask": None, "no_ask": None, **row} for row in rows],
            )

    def resolve_predictions(self, outcomes: dict[str, bool]) -> None:
        """Store the resolution of every recorded prediction of these markets."""
        if not outcomes:
            return
        with self.conn.cursor() as cursor:
            cursor.executemany(
                "UPDATE engine_predictions SET outcome = %s "
                "WHERE market_id = %s AND outcome IS NULL",
                [(outcome, market_id) for market_id, outcome in outcomes.items()],
            )

    def unresolved_events(self, since: date) -> list[str]:
        """Events with predictions still waiting for an outcome, from ``since``."""
        rows = self.conn.execute(
            "SELECT DISTINCT event_id FROM engine_predictions "
            "WHERE outcome IS NULL AND target_date >= %s ORDER BY event_id",
            (since,),
        ).fetchall()
        return [row[0] for row in rows]

    def skill(self, since: datetime, min_n: int) -> Skill:
        """Model against market over resolved tradable predictions since ``since``."""
        model = _LOSS_SQL.format(col="p", clip=CLIP)
        market = _LOSS_SQL.format(col="market_p", clip=CLIP)
        row = self.conn.execute(
            f"""
            SELECT count(*), count(DISTINCT event_id), avg({model}), avg({market})
            FROM engine_predictions
            WHERE outcome IS NOT NULL AND tradable AND slot >= %s
            """,
            (since,),
        ).fetchone()
        n, events, model_loss, market_loss = row if row else (0, 0, None, None)
        return Skill(
            n=int(n),
            events=int(events),
            model_loss=_f(model_loss),
            market_loss=_f(market_loss),
            min_n=min_n,
        )

    def prune_predictions(self, before: datetime) -> None:
        self.conn.execute("DELETE FROM engine_predictions WHERE slot < %s", (before,))

    def upsert_forecast(
        self, station_icao: str, target_date: date, forecast: EnsembleForecast
    ) -> None:
        times, members = forecast.storage_rows()
        self.conn.execute(
            """
            INSERT INTO engine_forecasts
                (station_icao, target_date, model, fetched_at, latitude, longitude,
                 times, members)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (station_icao, target_date, model, fetched_at) DO NOTHING
            """,
            (
                station_icao,
                target_date,
                forecast.model,
                forecast.fetched_at,
                forecast.latitude,
                forecast.longitude,
                Jsonb(times),
                Jsonb(members),
            ),
        )

    def latest_forecast(
        self, station_icao: str, target_date: date, model: str, *, before: datetime
    ) -> EnsembleForecast | None:
        row = self.conn.execute(
            """
            SELECT model, fetched_at, latitude, longitude, times, members
            FROM engine_forecasts
            WHERE station_icao = %s AND target_date = %s AND model = %s
              AND fetched_at <= %s
            ORDER BY fetched_at DESC
            LIMIT 1
            """,
            (station_icao, target_date, model, before),
        ).fetchone()
        if row is None:
            return None
        stored_model, fetched_at, latitude, longitude, times, members = row
        return EnsembleForecast.from_storage(
            model=stored_model,
            fetched_at=fetched_at,
            latitude=float(latitude),
            longitude=float(longitude),
            times=times,
            members=members,
        )

    def prune_forecasts(self, before: datetime) -> None:
        self.conn.execute("DELETE FROM engine_forecasts WHERE fetched_at < %s", (before,))
