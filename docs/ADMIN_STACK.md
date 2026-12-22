# Admin console

This is a read-only operations console for the trading engine. It is built with FastAPI
(`src/polyweather/admin`), and its React + Vite SPA (`web/admin`) is served from
`web/admin/dist` by the same process (`scripts/admin_server.py`).

## Pages

| Page | Route | Shows |
|---|---|---|
| Today | `/` | Equity curve and account figures. *Focus* shows one city: its temperature curve, expected final high and bracket ladder, plus a station map; *All cities* lists every event. Each event has its running max, model `p` / `p_lcb` and market-implied `Mkt %` per bracket, quotes, positions. A bracket whose model and market differ by 25 points or more is shaded amber; an anchored event with such an open bracket gets a *Disagreement* pill. Events with no prices and no positions sit behind *Show inactive* |
| Positions | `/positions` | Open and settled positions with cost, mark and P&L |
| Orders | `/orders` | Orders, including fills and exit reason |
| Performance | `/performance` | Equity, realized P&L and performance over time; own-trade calibration (closed trades bucketed by entry model probability against their win rate and entry price); a trade journal with one row per position, filterable by city and outcome |
| Strategy | `/strategy` | Active settings of the latest cycle, model against market log loss, consensus brake, stations and configuration changes |
| System | `/system` | Data freshness, engine cycles, halt state and configuration |

## API

Data endpoints are read-only `GET` routes with `Cache-Control: no-store`.
Except for `/api/v1/today` and event observations, they take
`?mode=paper|live`, defaulting to paper. The only `POST` routes are session
login and logout; neither changes engine data.

| Endpoint | Content |
|---|---|
| `/api/v1/meta` (`GET`, public) | Version and whether a password is required |
| `/api/v1/auth/login` (`POST`) | Password sign-in; sets the session cookie and returns a sanitized `next` path |
| `/api/v1/auth/logout` (`POST`) | Clears the session cookie |
| `/api/v1/auth/me` (`GET`) | Session metadata |
| `/api/v1/summary` | Equity, cash, exposure and today's P&L |
| `/api/v1/events` | Per-event engine state (`engine_event_state`). Each bracket adds `market_p` (YES mid, else 1 − NO mid, else null) and `gap = p − market_p`; each event adds `disagreement` |
| `/api/v1/positions` | `engine_positions` |
| `/api/v1/orders` | `engine_orders` |
| `/api/v1/performance` | Equity curve and realized results |
| `/api/v1/journal` | One row per position with fills: entry model probability (first filled buy), average entry price, invested, exit route (settled won/lost, sold with its rule, open), realized P&L and ROI; plus calibration buckets. A trade wins when it settled in the money or was sold at a profit |
| `/api/v1/system` | Freshness, cycles and configuration |
| `/api/v1/today` | Today's dashboard context: events, running highs, quotes and positions |
| `/api/v1/events/{event_id}/observations` | Observed and forecast series for one event |
| `/api/v1/strategy` | Active strategy configuration and rule inputs |

`/healthz` checks the process and `/readyz` checks Postgres.

## Security and deployment

- Set `ADMIN_PASSWORD` and `ADMIN_SECRET` (32+ chars) to enable the console.
  `ADMIN_ALLOW_ANONYMOUS=1` works only with a loopback bind. Without either
  setting, the process exits cleanly.
- Sessions use a signed HttpOnly `SameSite=Lax` cookie. Login is rate-limited
  and both auth routes check the request origin; there are no engine write routes.
  `ADMIN_API_TOKEN` enables bearer access for scripts. The Content Security
  Policy allows scripts only from the same origin; the pre-paint theme
  bootstrap is served as `/theme-init.js`.
- Set `ADMIN_DATABASE_URL` to use a read-only Postgres role. Otherwise the
  console falls back to `DATABASE_URL`.
- Docker binds the app to `127.0.0.1:8080`. Caddy (`docker/Caddyfile`)
  terminates TLS on `POLYWEATHER_DOMAIN` and is the only proxy trusted through
  `FORWARDED_ALLOW_IPS`.
- Local: `make web` builds the SPA and `make admin` serves it.
