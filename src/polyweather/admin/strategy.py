"""The engine's configuration as recorded by its cycles, and how it changed.

Every finished cycle stores the public engine configuration (``config``). The
strategy view shows the latest one per mode, the engine defaults for reference,
the stations the engine has been pricing and each change of configuration
between consecutive finished cycles.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from polyweather.admin.store import AdminStore, Mode, _utc
from polyweather.engine.config import EngineConfig
from polyweather.engine.consensus import ConsensusBrake

CHANGE_LIMIT = 200
STATION_DAYS = 7

# Consecutive finished cycles whose config differs, newest first. The first
# finished cycle of the mode is kept as the initial configuration.
_CHANGES_SQL = """
SELECT cycle_id, finished_at, config, previous, n
FROM (
    SELECT cycle_id, started_at, finished_at, config,
           lag(config) OVER w AS previous,
           row_number() OVER w AS n
    FROM engine_cycles
    WHERE mode = %(mode)s AND finished_at > started_at
    WINDOW w AS (ORDER BY started_at, cycle_id)
) c
WHERE n = 1 OR config IS DISTINCT FROM previous
ORDER BY started_at DESC, cycle_id DESC
LIMIT %(limit)s
"""


def flatten_config(config: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Nested objects become dotted keys: ``{"policy": {"min_prob": 0.8}}`` ->
    ``{"policy.min_prob": 0.8}``."""
    flat: dict[str, Any] = {}
    for key, value in config.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            flat.update(flatten_config(value, f"{name}."))
        else:
            flat[name] = value
    return flat


def config_diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Keys whose value differs, sorted; ``kind`` tells added/removed/changed apart."""
    old = flatten_config(before)
    new = flatten_config(after)
    changes = []
    for key in sorted(old.keys() | new.keys()):
        if key not in old:
            kind = "added"
        elif key not in new:
            kind = "removed"
        elif old[key] != new[key]:
            kind = "changed"
        else:
            continue
        changes.append({"key": key, "kind": kind, "old": old.get(key), "new": new.get(key)})
    return changes


def config_history(
    store: AdminStore, mode: Mode, limit: int = CHANGE_LIMIT
) -> list[dict[str, Any]]:
    """Configuration changes between consecutive finished cycles, newest first."""
    rows = store.conn.execute(_CHANGES_SQL, {"mode": mode, "limit": limit}).fetchall()
    history = []
    for row in rows:
        initial = row["n"] == 1
        changes = [] if initial else config_diff(row["previous"] or {}, row["config"] or {})
        if not initial and not changes:
            continue
        history.append(
            {
                "cycle_id": row["cycle_id"],
                "at": _utc(row["finished_at"]),
                "initial": initial,
                "changes": changes,
            },
        )
    return history


def _consensus_brake(
    store: AdminStore,
    mode: Mode,
    config: dict[str, Any] | None,
    account: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Current consensus brake state and the losses that explain it."""
    if not config or config.get("strategy") != "consensus":
        return None
    settings = config.get("consensus_brake") or {}
    try:
        brake = ConsensusBrake(
            max_losses=int(settings.get("max_losses", 3)),
            recent=int(settings.get("recent", 10)),
            drawdown=float(settings.get("drawdown", 0.15)),
        )
    except (TypeError, ValueError):
        return None
    reset_raw = config.get("consensus_reset_at")
    try:
        since = datetime.fromisoformat(str(reset_raw)) if reset_raw else None
    except ValueError:
        since = None
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    rows = store.conn.execute(
        """
        SELECT p.realized_pnl, p.closed_at, p.city, p.bracket_label, p.side, p.status
        FROM engine_positions p
        WHERE p.mode = %(mode)s AND p.status IN ('closed', 'settled')
          AND p.closed_at >= COALESCE(%(since)s, '-infinity'::timestamptz)
          AND EXISTS (
            SELECT 1 FROM engine_orders o
            WHERE o.mode = p.mode AND o.token_id = p.token_id AND o.action = 'BUY'
              AND o.filled_shares > 0 AND o.reason LIKE 'consensus:%%'
          )
        ORDER BY p.closed_at DESC, p.token_id
        """,
        {"mode": mode, "since": since},
    ).fetchall()
    pnls = [float(row["realized_pnl"]) for row in rows]
    bankroll = float(
        (account or {}).get("bankroll") or config.get("bankroll") or 100.0
    )
    reason = brake.reason(pnls, bankroll)
    losses = [
        {
            "city": row["city"],
            "bracket_label": row["bracket_label"],
            "side": row["side"],
            "pnl": float(row["realized_pnl"]),
            "closed_at": _utc(row["closed_at"]),
            "status": row["status"],
        }
        for row in rows[: brake.recent]
        if float(row["realized_pnl"]) < 0
    ]
    return {
        "active": reason is not None,
        "reason": reason,
        "reset_at": _utc(since),
        "recent": brake.recent,
        "max_losses": brake.max_losses,
        "drawdown": brake.drawdown,
        "considered": min(len(rows), brake.recent),
        "total_results": len(rows),
        "losses": losses,
    }


def strategy(store: AdminStore, mode: Mode, now: datetime) -> dict[str, Any]:
    latest = store.conn.execute(
        """
        SELECT cycle_id, finished_at, config, skill FROM engine_cycles
        WHERE mode = %(mode)s AND finished_at > started_at
        ORDER BY started_at DESC, cycle_id DESC LIMIT 1
        """,
        {"mode": mode},
    ).fetchone()
    account = store.account(mode)
    stations = store.conn.execute(
        """
        SELECT icao, min(station_id) AS station_id,
               string_agg(DISTINCT city, ', ' ORDER BY city) AS cities,
               min(unit) AS unit, count(*) AS events,
               count(*) FILTER (WHERE status = 'ok') AS priced
        FROM engine_event_state
        WHERE target_date >= %(since)s
        GROUP BY icao
        ORDER BY cities, icao
        """,
        {"since": now.date() - timedelta(days=STATION_DAYS)},
    ).fetchall()
    config = latest["config"] if latest else None
    return {
        "mode": mode,
        "now": now,
        "account": account,
        "config": config,
        "config_cycle_id": latest["cycle_id"] if latest else None,
        "config_at": _utc(latest["finished_at"]) if latest else None,
        # Model against market at the latest cycle (engine/skill.py); entries need it proven.
        "skill": latest["skill"] if latest else None,
        "consensus_brake": _consensus_brake(store, mode, config, account),
        "defaults": EngineConfig(mode=mode).public(),
        "stations": [
            {
                "icao": row["icao"],
                "station_id": row["station_id"],
                "cities": row["cities"],
                "unit": row["unit"],
                "events": int(row["events"]),
                "priced": int(row["priced"]),
            }
            for row in stations
        ],
        "station_days": STATION_DAYS,
        "history": config_history(store, mode),
    }
