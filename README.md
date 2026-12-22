<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/brand/logo.svg">
    <img src="assets/brand/logo.svg" alt="PolyWeather" width="360">
  </picture>
</h1>

<p align="center"><strong>Trading Polymarket temperature markets from live airport observations.</strong></p>

<p align="center">
  <a href="https://github.com/Rodvask/PolyWeather/releases/latest"><img src="https://img.shields.io/github/v/release/Rodvask/PolyWeather?color=2E6BFF&label=release" alt="Latest release"></a>
  <a href="https://github.com/Rodvask/PolyWeather/actions/workflows/ci.yml"><img src="https://github.com/Rodvask/PolyWeather/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.13%E2%80%933.14-2E6BFF?logo=python&logoColor=white" alt="Python 3.13–3.14"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2E6BFF" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/default-paper%20trading-FFB020" alt="Paper trading by default">
  <img src="https://img.shields.io/badge/status-in%20development-E5484D" alt="Status: in development">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-decides">How it decides</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#live-mode">Live mode</a> ·
  <a href="docs/COMMANDS.md">Commands</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

<p align="center"><sub>Independent open-source project. Not affiliated with or endorsed by Polymarket. Not financial advice.</sub></p>

> [!CAUTION]
> **PolyWeather is in development, and we do not recommend live trading for
> now.** Paper results so far are negative, and neither strategy has shown a
> proven edge over the market. Strategies, settings and defaults can still
> change between releases. Use paper mode.

<p align="center">
  <img src="docs/images/dashboard-today.png" alt="PolyWeather dashboard: equity, open positions and the cities being tracked" width="900">
</p>

## Why PolyWeather

Polymarket lists a market every day for the **highest temperature** in about 50
cities, split into brackets such as `70-71°F` or `12°C`. Each market settles on
the airport's official METAR reports for that day.

The key fact is simple: **the daily high can only go up.** Once the airport has
reported 30 °C, every bracket below 30 °C is dead, and late in the afternoon the
high is usually already in. PolyWeather watches those reports every minute,
estimates how much the high can still rise, and trades the brackets the market
has not priced correctly yet.

- **Observation first.** The engine starts from what has already been measured
  at the airport and each station's own history, then blends a point-in-time
  ensemble forecast for the rest of the current local day.
- **Both sides.** Buys **YES** on the bracket that will hold the high or **NO**
  on brackets it will not reach.
- **Two strategies.** `edge` trades where the model disagrees with the market;
  `consensus` follows the market's favourite when the model agrees.
- **Manages positions.** Takes profit when the bid reaches 98¢, or holds to the
  official resolution.
- **Safe by default.** Paper trading unless you explicitly confirm real money.
- **One dashboard.** Equity, positions, orders, performance and every city's
  ladder, for paper and live side by side.

## Quick start

You need Git and Docker with Compose.

```bash
git clone https://github.com/Rodvask/PolyWeather.git
cd PolyWeather
cp .env.example .env      # set POSTGRES_PASSWORD, ADMIN_PASSWORD and ADMIN_SECRET
make docker-up            # database, engine, quote recorder, dashboard, HTTPS proxy
make docker-health        # check that data is flowing
```

Open `https://localhost` (or your `POLYWEATHER_DOMAIN`) and sign in with
`ADMIN_PASSWORD`. On `localhost` Caddy uses a self-signed certificate, so the
browser asks you to accept it once; `http://127.0.0.1:8080` also works on the
server itself. The engine starts in **paper mode with a $100 bankroll**; no
keys or accounts are needed.

Do not expect trades right away: the default `edge` strategy only records
predictions until the model has beaten the market over at least 200 resolved
ones. The dashboard's **Strategy** page shows the progress.

The first run should load METAR history for the stations so the model has
analog days:

```bash
docker compose -f docker/compose.yaml exec app python scripts/backfill_iem.py --start 2023-10-01
```

<details>
<summary><strong>Run without Docker</strong></summary>

Requires Python 3.13–3.14. `make setup` starts a local Postgres container,
installs the dependencies and applies the migrations.

```bash
make setup
make engine-once   # one paper cycle, then exit
make engine        # run continuously
make wss           # optional: record quotes and trades (second terminal)
make admin         # dashboard on http://127.0.0.1:8080
```

Linux servers can run everything as systemd user units: `make services`
(see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)).
</details>

## How it decides

Every minute, for each city whose market is open today:

```mermaid
flowchart LR
  A[Airport METARs<br/>and station history] --> C[Probability<br/>per bracket]
  F[Ensemble<br/>forecast] --> C
  C --> D{Strategy rules<br/>and risk limits}
  M[YES and NO<br/>order books] --> D
  D -- pass --> E[Buy YES or NO]
  D -- fail --> W[Wait]
  E --> G[Hold or sell]
```

1. **Measure.** The running high counts only routine METARs, rounded exactly as
   the market settles.
2. **Estimate.** From the station's past days in the same season, at the same
   local time and with a similar gap between the high and the current
   temperature, it measures how much the high still rose. For the current
   local day it blends that distribution (65%) with an Open-Meteo ensemble
   forecast (35%) anchored to the latest observation, so only the forecast
   change from now to the rest of the day matters. That gives each bracket a
   probability `p` and a conservative 90% lower bound.
3. **Apply the strategy.** `ENGINE_STRATEGY` selects the entry rules:

   | | `edge` (default) | `consensus` |
   |---|---|---|
   | Idea | The model knows better than the price | The market is right and the model confirms it |
   | Buys when | `p ≥ 80%` and the lower bound beats the price plus the fee by at least 5¢ | The market gives the side at least 93%, the model's lower bound is at least 95% and the ask is at most 95¢ |
   | Needs an anchored day | Yes: at most 10% of similar days still rose 3 °F / 2 °C or more, and the latest METAR is below the day's high | No |
   | Needs proven skill | Yes: the model's log loss must beat the market's over at least 200 resolved predictions and 20 events in 14 days | No |
   | Size | Quarter-Kelly, at most 10% of equity per order and per city and day, 90% in total | 3% of equity, one entry per city and day, 30% in total |
   | Sells | When the bid is worth more than the model says, or at 98¢ | At 98¢ |
   | Extra brake | None | Pauses after 3 losses in the last 10 positions or a 15% drawdown, until reset |

4. **Limit risk.** Both strategies stop opening positions from 5 minutes before
   the next METAR is due until it arrives, and for the rest of the UTC day
   after losing 15%.
5. **Settle.** Positions that are not sold are held to the official resolution.

<details>
<summary><strong>Example: Los Angeles at 3 pm, high so far 72 °F</strong></summary>

| Bracket | Model | Market | What `edge` does |
|---|---|---|---|
| 68-69°F | 0% (already passed) | NO at 99.9¢ | Nothing: no edge left |
| 70-71°F | 0% (already passed) | NO at 99.9¢ | Nothing: no edge left |
| **72-73°F** | **96%** | YES at 88¢ | **Buys YES** if 96% (lower bound 92%) beats 88¢ + fee by 5¢ |
| 74-75°F | 4% | NO at 85¢ | **Buys NO** if 96% chance of not reaching it beats 85¢ + fee by 5¢ |
| 76°F or higher | 0% | NO at 99¢ | Nothing |

This assumes an anchored day and proven model skill. It takes the best of these
per city and cycle, then keeps managing it.
</details>

## The dashboard

| Page | What you see |
|---|---|
| **Today** | Equity, cash, exposure and P&L; the equity curve; a map and list of cities; and, per city, the temperature so far, the expected final high and the model and market probability of every bracket |
| **Positions** | Open positions marked to the best bid, closed or settled history, and the win rate needed to break even |
| **Orders** | Every buy and sell with the reason behind it |
| **Performance** | Equity and drawdown, P&L by day, city and side, calibration and a trade journal |
| **Strategy** | Active settings, how the model compares with the market, the consensus brake and recent configuration changes |
| **System** | Engine cycles and errors, active configuration, data freshness per station |

Switch between **Paper** and **Live** at the top. The dashboard is read-only:
it never places orders. Details in [docs/ADMIN_STACK.md](docs/ADMIN_STACK.md).

## Configuration

Everything lives in `.env` ([`.env.example`](.env.example) documents every
value). The settings you are most likely to change:

| Setting | Default | Meaning |
|---|---|---|
| `ENGINE_MODE` | `paper` | `paper` or `live` |
| `ENGINE_PAPER_BANKROLL` | `100` | Starting paper bankroll (USDC) |
| `ENGINE_LIVE_BANKROLL` | `20` | Maximum capital the live engine uses |
| `ENGINE_MIN_PROB` | `0.80` | Minimum model probability to buy |
| `ENGINE_MIN_EDGE` | `0.05` | Minimum edge per share after fees, against the lower bound |
| `ENGINE_MAX_OPEN_TAIL` | `0.10` | How anchored the day must be before entering |
| `ENGINE_REPORT_GUARD_MIN` | `5` | No entries from this many minutes before the next METAR is due until it arrives |
| `ENGINE_MIN_DROP` | `1` | No entries until the latest METAR is this many degrees below the day's high (`0` disables) |
| `ENGINE_FORECAST_WEIGHT` | `0.35` | Weight of the anchored ensemble forecast against historical analog days for the current local day (`0` disables) |
| `ENGINE_FORECAST_REFRESH_MIN` | `60` | Minutes between fresh ensemble snapshots per station and local day |
| `ENGINE_FORECAST_MAX_AGE_MIN` | `180` | Maximum age of a forecast snapshot before falling back to analog-only pricing |
| `ENGINE_FORECAST_MODEL` | `ecmwf_ifs025` | Open-Meteo ensemble model identifier |
| `ENGINE_SKILL_MIN_N` | `200` | No entries until the model beats the market's log loss over this many resolved predictions (`0` disables) |
| `ENGINE_SKILL_DAYS` | `14` | Window of resolved predictions for that comparison |
| `ENGINE_STRATEGY` | `edge` | `edge` bets the model against the market; `consensus` backs the market's favourite only when the model agrees |
| `ENGINE_CONSENSUS_MIN_MARKET` / `_MIN_MODEL` / `_MAX_PRICE` | `0.93` / `0.95` / `0.95` | Consensus entry: market probability, model 90% lower bound and highest price |
| `ENGINE_CONSENSUS_STAKE` | `0.03` | Share of equity per consensus entry (one per city and day) |
| `ENGINE_CONSENSUS_MAX_EXPOSURE` | `0.30` | Maximum share of equity in total open consensus positions |
| `ENGINE_CONSENSUS_BRAKE_LOSSES` | `3` | Pause consensus entries after this many losses in the last 10 finished (`0` disables) |
| `ENGINE_CONSENSUS_BRAKE_DRAWDOWN` | `0.15` | Also pause once consensus P&L since the reset falls this share of the bankroll below its peak |
| `ENGINE_CONSENSUS_RESET_AT` | empty | Count only consensus positions closed after this time (restarts a tripped brake; `make reset-consensus` moves it to now) |
| `ENGINE_KELLY_FRACTION` | `0.25` | Fraction of Kelly used to size orders |
| `ENGINE_MAX_EVENT_FRACTION` | `0.10` | Maximum share of equity in one city and day |
| `ENGINE_DAILY_LOSS_LIMIT` | `0.15` | Pause new entries after this daily loss |
| `ENGINE_TAKE_PROFIT` | `0.98` | Sell when the bid reaches this price |
| `ENGINE_STATIONS` | all | Comma-separated ICAO codes to trade, e.g. `KLAX,EGLC` |
| `POLYWEATHER_DOMAIN` | `localhost` | Domain for the dashboard's HTTPS certificate |

### Trade notifications

Get a message for every buy, sell and settlement. Set either or both in `.env`
and restart:

- `TRADE_WEBHOOK_URL`: a Discord or Slack incoming-webhook URL.
- `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`: create a bot with
  [@BotFather](https://t.me/BotFather), send it a message, then read your chat
  id from `https://api.telegram.org/bot<token>/getUpdates`.

```text
[PAPER] BUY NO Chengdu 13°C (2026-12-09)
8.87 @ 0.790 = $7.01 · model 91.2%
```

## Live mode

> [!CAUTION]
> **Not recommended for now.** Live mode trades real money on Polymarket, and
> the project is still in development without a proven edge. A good paper
> streak is not enough evidence: `consensus` buys near 95¢, so a single loss
> erases many wins.

The live executor exists and stays behind an explicit confirmation. The steps
are documented for development; if you use it anyway, only risk money you can
afford to lose.

1. Fund a Polymarket wallet with a small amount.
2. In `.env`, set:

   ```bash
   ENGINE_MODE=live
   ENGINE_LIVE_BANKROLL=20
   ENGINE_LIVE_CONFIRM=I-UNDERSTAND-REAL-MONEY
   POLYMARKET_PRIVATE_KEY=...
   POLYMARKET_WALLET_ADDRESS=...
   ```

   The engine refuses to start in live mode without the confirmation, the key
   and the wallet address. The bankroll defaults to 20.
3. Restart (`make docker-up`) and watch the **Live** view of the dashboard.
   Outside Docker, first install the exchange client:
   `.venv/bin/python -m pip install -e '.[live]'`.
4. Stop new orders at any moment by creating the halt file, and remove it to
   allow them again:

   ```bash
   docker compose -f docker/compose.yaml exec app touch .runtime/HALT   # halt
   docker compose -f docker/compose.yaml exec app rm .runtime/HALT      # resume
   ```

   Outside Docker, use `make halt` and `make resume`.

Live orders are fill-and-kill with a price limit, so nothing is left resting on
the book. Keep your private key only in `.env`, which git ignores.

## Markets covered

Every Polymarket.com daily-high market that settles on an airport METAR:
New York, Chicago, Los Angeles, Miami, Houston, Dallas, Austin, Atlanta,
Denver, Seattle and San Francisco in the US, plus London, Paris, Madrid,
Munich, Milan, Amsterdam, Warsaw, Toronto, Tokyo, Seoul, Singapore, Buenos Aires,
São Paulo, Mexico City and more than 20 others. See [docs/STATIONS.md](docs/STATIONS.md).

## Project layout

```text
src/polyweather/engine/   model, decisions, execution, persistence (the trading engine)
src/polyweather/domain/   stations, brackets, settlement rules, market catalog
src/polyweather/data/     Gamma, METAR, IEM, ensemble forecast and WebSocket clients
src/polyweather/admin/    dashboard API
web/admin/                dashboard UI (React)
scripts/                  engine, recorders, backfills, health checks
docker/ deploy/           Docker Compose and systemd deployment
```

## Documentation

| Guide | Contents |
|---|---|
| [Commands](docs/COMMANDS.md) | Every script and the advanced engine settings (`make help` lists the targets) |
| [Deployment](docs/DEPLOYMENT.md) | Docker, systemd, HTTPS, schedules and backups |
| [Dashboard](docs/ADMIN_STACK.md) | Pages, API and security of the admin console |
| [Stations](docs/STATIONS.md) | Cities, airports and settlement details |
| [Releasing](docs/RELEASING.md) | Versioning, release process and upgrades |
| [Brand](docs/BRAND.md) | Logo, colors and usage |

## Contributing

Issues and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md)
for setup, the commit message format and the checks CI runs; report security
issues privately as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). PolyWeather is provided as is, without warranty. Trading
prediction markets involves risk of loss, and it may be restricted where you
live; you are responsible for complying with local law and Polymarket's terms.
