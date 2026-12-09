<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/brand/logo.svg">
    <img src="assets/brand/logo.svg" alt="PolyWeather" width="360">
  </picture>
</h1>

<p align="center"><strong>Trading Polymarket temperature markets from live airport observations.</strong></p>

<p align="center">
  <a href="https://github.com/Rodvask/PolyWeather/actions/workflows/ci.yml"><img src="https://github.com/Rodvask/PolyWeather/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2E6BFF" alt="License: MIT"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.13%E2%80%933.14-2E6BFF?logo=python&logoColor=white" alt="Python 3.13–3.14"></a>
</p>

<p align="center"><sub>Independent open-source project. Not affiliated with or endorsed by Polymarket.</sub></p>

An observation-driven trading engine for Polymarket daily **highest**-temperature
ladders, built in Python on Postgres. Paper trading is the default; live trading
needs an explicit confirmation.

## How it works

Every `ENGINE_INTERVAL_S` (60 s) `scripts/engine.py`:

1. Loads today's highest-temperature ladders from Gamma for the trading stations.
2. Fetches AWC METARs and records them in `metar_reports`.
3. Prices each bracket. The settlement value is `running max + remaining rise`.
   The rise distribution is empirical: it comes from the station's own history,
   using days in the same season, at the same local hour, with the same gap
   between the running max and the current temperature. The bracket probability
   `p` has a 90% Wilson lower bound `p_lcb`.
4. Buys YES or NO when `p ≥ ENGINE_MIN_PROB` and
   `p_lcb − price − fee ≥ ENGINE_MIN_EDGE`. Each order is sized at ¼-Kelly,
   capped per order, per event and in total, and new entries stop after the
   daily loss limit is hit.
5. Exits a position in one of two ways. A fair-value sell happens when
   `bid ≥ p + ENGINE_EXIT_MARGIN`. A take-profit sell happens when the bid
   reaches 0.99. Any position still held settles from the Polymarket resolution.
6. Writes everything to the `engine_*` tables: cycles, event state, orders and
   positions. Paper and live are separated by `mode`.

`scripts/collect_wss.py` records CLOB quotes, trades and L2 updates for the
tracked ladders. `scripts/backfill_iem.py` fills in METAR history from the IEM
archive.

## Quick start

```bash
cp .env.example .env
make docker-up        # Postgres + app (engine, WSS, admin, scheduler) + Caddy
make docker-health
```

To run locally instead:

```bash
make setup
make engine-once      # one paper cycle
make engine           # loop
make wss              # quote recorder (another terminal)
```

## Paper → live

1. Run in paper mode (`ENGINE_MODE=paper`, bankroll `ENGINE_PAPER_BANKROLL=100`)
   until the dashboard shows enough settled trades.
2. Install the live extra: `uv sync --extra live`. The Docker image already
   includes it.
3. In `.env`, set `ENGINE_MODE=live`, `ENGINE_LIVE_BANKROLL` (default 20),
   `ENGINE_LIVE_CONFIRM=I-UNDERSTAND-REAL-MONEY`, `POLYMARKET_PRIVATE_KEY` and
   `POLYMARKET_WALLET_ADDRESS`. If any of these is missing, the engine refuses to
   start.
4. Restart the engine.
5. To stop new orders at any time, run `make halt`, which creates
   `.runtime/HALT`. `make resume` removes it. In Docker, run
   `docker compose exec app touch .runtime/HALT`.

Never commit `.env`.

## Commands

| Command | What it does |
|---|---|
| `make engine` / `make engine-once` | Run the engine in a loop / for a single cycle |
| `make wss` | WebSocket quote/trade/L2 recorder |
| `make halt` / `make resume` | Block / allow new orders |
| `make health` | Check METAR, quote and engine-cycle freshness |
| `make migrate` | Apply migrations |
| `make web` / `make admin` | Build / serve the admin dashboard |
| `make test` / `make lint` / `make check` | Run tests / lint / both |
| `make docker-up` / `make docker-logs` / `make docker-down` | Manage the Docker stack |
| `make services` / `make status` | Install and inspect the systemd units |

See [docs/COMMANDS.md](docs/COMMANDS.md) for the full list.

## Dashboard

The admin console (FastAPI + React) shows the engine's equity, positions, orders,
per-event model state and data freshness. To enable it, set `ADMIN_PASSWORD` and
`ADMIN_SECRET` in `.env`. See [docs/ADMIN_STACK.md](docs/ADMIN_STACK.md).

## Documents

- [Commands](docs/COMMANDS.md)
- [Deployment](docs/DEPLOYMENT.md)
- [Stations](docs/STATIONS.md)
- [Releasing](docs/RELEASING.md)

This is not financial advice. Not trading is a valid outcome. License: [MIT](LICENSE).
