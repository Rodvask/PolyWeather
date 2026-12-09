# Admin console

This is a read-only operations console for the trading engine. It is built with FastAPI
(`src/polyweather/admin`), and its React + Vite SPA (`web/admin`) is served from
`web/admin/dist` by the same process (`scripts/admin_server.py`).

## Pages

| Page | Route | Shows |
|---|---|---|
| Today | `/` | One card per event: running max, model `p` / `p_lcb` and market-implied `Mkt %` per bracket, quotes, positions. A bracket whose model and market differ by 25 points or more is shaded amber; an anchored event with such an open bracket gets a *Disagreement* pill. Events with no prices and no positions sit behind *Show inactive* |
| Positions | `/positions` | Open and settled positions with cost, mark and P&L |
| Orders | `/orders` | Orders, including fills and exit reason |
| Performance | `/performance` | Equity, realized P&L and performance over time; own-trade calibration (closed trades bucketed by entry model probability against their win rate and entry price); a trade journal with one row per position, filterable by city and outcome |
| System | `/system` | Data freshness, engine cycles, halt state and configuration |

## API

All endpoints are `GET`, read-only and `Cache-Control: no-store`. Each takes
`?mode=paper|live`, defaulting to paper.

| Endpoint | Content |
|---|---|
| `/api/v1/summary` | Equity, cash, exposure and today's P&L |
| `/api/v1/events` | Per-event engine state (`engine_event_state`). Each bracket adds `market_p` (YES mid, else 1 − NO mid, else null) and `gap = p − market_p`; each event adds `disagreement` |
| `/api/v1/positions` | `engine_positions` |
| `/api/v1/orders` | `engine_orders` |
| `/api/v1/performance` | Equity curve and realized results |
| `/api/v1/journal` | One row per position with fills: entry model probability (first filled buy), average entry price, invested, exit route (settled won/lost, sold with its rule, open), realized P&L and ROI; plus calibration buckets. A trade wins when it settled in the money or was sold at a profit |
| `/api/v1/system` | Freshness, cycles and configuration |

`/healthz` checks the process and `/readyz` checks Postgres.

## Security and deployment

- Set `ADMIN_PASSWORD` and `ADMIN_SECRET` (32+ chars) to enable the console.
  `ADMIN_ALLOW_ANONYMOUS=1` works only with a loopback bind. Without either
  setting, the process exits cleanly.
- Sessions use a signed HttpOnly `SameSite=Lax` cookie. Login is rate-limited,
  origin checks apply, and there are no write routes. `ADMIN_API_TOKEN` enables
  bearer access for scripts.
- Set `ADMIN_DATABASE_URL` to use a read-only Postgres role. Otherwise the
  console falls back to `DATABASE_URL`.
- Docker binds the app to `127.0.0.1:8080`. Caddy (`docker/Caddyfile`)
  terminates TLS on `POLYWEATHER_DOMAIN` and is the only proxy trusted through
  `FORWARDED_ALLOW_IPS`.
- Local: `make web` builds the SPA and `make admin` serves it.
