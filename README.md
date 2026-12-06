# PolyWeather

A paper-trading research bot for Polymarket daily temperature markets, built in Python on Postgres.

PolyWeather collects weather forecasts, airport observations, market order books and
settlement labels. It turns them into per-bracket probabilities, compares those
probabilities with the market price, and records what it **would** have traded.
It does not place live orders.

## At a glance

| Area | Details |
|---|---|
| **Goal** | Find a repeatable edge in daily temperature brackets before risking capital |
| **Venue** | Polymarket.com (global); Polymarket US settlement rules are supported for research |
| **Market** | Daily highest/lowest temperature brackets |
| **Stations** | KLAX, KHOU, KDEN, KSEA, KMIA (KBKF appears in historical Denver data) |
| **Mode** | Paper/shadow only; live execution is not enabled |
| **Stack** | Python 3.13-3.14, Postgres 16, Polymarket CLOB WebSocket, in-repo fill engine |
| **Status** | End-to-end research system; no proven live edge yet |

## Quick start

### Docker (recommended)

Requirements: Git and Docker with Compose. Python is not needed on the host.

```bash
git clone https://github.com/Rodvask/PolyWeather.git
cd PolyWeather
cp .env.example .env
make docker-up
make docker-health
```

`make docker-up` builds and starts the app, database, and Caddy reverse proxy.
The app applies migrations, collects data, runs the paper scheduler and exposes
the operations jobs. The first cycle takes a few minutes. Use
`make docker-logs` to follow it and `make docker-down` to stop it.

Set `ADMIN_PASSWORD` and a 32+ character `ADMIN_SECRET` (`openssl rand -hex 32`) in `.env` to enable the read-only admin console. The Compose
stack terminates TLS with Caddy and serves it at
<https://5-189-164-189.sslip.io>; the app itself binds only host loopback
(`127.0.0.1:8080`). For a local, password-less instance, set
`ADMIN_ALLOW_ANONYMOUS=1` with `ADMIN_HOST=127.0.0.1` instead. Without either
option the admin process exits and the automation keeps running.

### Local Python

```bash
make setup   # creates .env, starts Postgres, installs deps, applies migrations
make run     # collectors in the foreground
# in another terminal:
make health
```

`make start` is the Linux/systemd alternative (`make setup` + `make services`).
No API keys are required for the public collectors; `ALERT_WEBHOOK_URL` is optional.

### Useful commands

| Command | What it does |
|---|---|
| `make docker-health` | Check data freshness inside the Docker stack |
| `make dashboard` | Render a static HTML/JSON operations dashboard |
| `make web` | Build the React admin console |
| `make admin` | Serve the admin console locally on `127.0.0.1:8080` |
| `make health` | Check freshness and source health |
| `make gate` | Evaluate the documented G1 evidence gate |
| `make nowcast` | Run one intraday nowcast tick |
| `make shadow` | Run one paper-trading cycle |
| `make markouts ARGS="--start 2026-11-10"` | Report post-fill markouts for shadow buys |
| `make execution ARGS="--start 2026-11-10 --shares 5"` | Compare maker/taker entries |
| `make relative RUN_ID=<id>` | Rank read-only relative-value pairs |
| `make test` / `make lint` | Run tests / lint before a PR |
| `make status` / `make stop` / `make restart` | Manage the systemd automation target |

The admin console is read-only. It shows live health, recent model runs, the paper
ledger, data freshness and automation readiness. It uses a signed HttpOnly session
cookie and has no write routes; see [docs/ADMIN_STACK.md](docs/ADMIN_STACK.md).

The full CLI catalog is in [docs/COMMANDS.md](docs/COMMANDS.md).

## How it works

1. **Collect point-in-time data.** Gamma market metadata, CLOB/WSS books and
   trades, AWC/IEM METAR observations, NWS CLI reports and Open-Meteo ensemble
   forecasts. Every row keeps its observation time; later data is never used
   for an earlier decision.
2. **Model the settlement rule, not just the weather.** Polymarket temperature
   markets settle on the daily maximum or minimum of routine METAR reports,
   not on a generic forecast. Station and source exceptions are resolved per
   event.
3. **Estimate bracket probabilities.** A bias-corrected multi-model ensemble
   provides the daily baseline; an intraday nowcast updates the remaining
   extreme as new METAR reports arrive; calibration and confidence bounds turn
   the result into `p_lcb`/`p_ucb` per bracket.
4. **Paper-trade only when costs are covered.** The strategy sizes an order
   against visible depth, fees, spread and slippage, caps it with risk limits,
   and records a shadow fill. If there is no edge after costs, it does nothing.
5. **Settle and score.** Shadow decisions are settled with official labels and
   compared with the market. A model is promoted only on out-of-sample
   statistical and economic evidence.

## What is verified

These are short summaries; the full measurements and dates are in
[docs/EVIDENCE.md](docs/EVIDENCE.md).

- **Settlement parser:** 275/275 clean-window winner labels contain the METAR
  value, with 0 station mismatches.
- **Market size:** the five-station shortlist passes $10k/day over 30 days;
  the current catalog has 206 events / 2,267 markets.
- **Daily baseline loses to the market:** at the 06:00 cutoff, GFS lead-1 Brier
  is 0.7783 versus 0.5549 for the market on 161 closed highest events.
- **Intraday nowcast is promising, not proven:** on the expanded 270-event
  sample at 15:00, Brier is 0.2349 versus 0.2902 for the market, but log loss
  is 0.5223 versus 0.5194 (market wins) and the calibration slope fails the
  gate. One forward day is not evidence of edge.
- **Execution is still paper:** fills are simulated from stored books; there
  are no live orders, redemptions or confirmed real fills.

## Current limitations

- **No proven net edge.** The market is a strong forecaster; backtests without
  historical L2 and real fills are not enough to trade.
- **Paper fills only.** Fees are validated offline against the documented
  formula; a real fill and reconciliation remain open.
- **Limited history.** Historical L2 is unavailable; forward books started in
  November 2026. Raw top-of-book quotes are retained for 8 days, so older
  microstructure is not available for replay; `price_history` and settlement
  labels remain the long-term market record. The ensemble archive is still
  young.
- **Protocol transition.** Polymarket weather markets move from CTF v1 to
  Protocol v2 on 2026-11-23/24. The app dual-reads both; current v2 books are
  empty until Polymarket seeds liquidity.
- **Research, not financial advice.** No trades is a valid outcome.

## Repository layout

```text
src/polyweather/   domain, data, models, execution, risk, storage, ops
scripts/           CLI entry points for collection, scoring and operations
docs/              design, research, evidence, deployment and roadmap
deploy/            systemd units and installer
docker/            Compose stack and image
tests/             unit and integration tests
```

## Deployment

- **Docker:** `make docker-up`, then `make docker-health`; see the
  [deployment guide](docs/DEPLOYMENT.md) for processes, cron jobs and backups.
- **Linux user systemd:** install with `./deploy/install-systemd.sh`, then
  enable `polyweather.target`; details and verification commands are in the
  [deployment guide](docs/DEPLOYMENT.md).

Champion promotion/rollback and any live execution remain explicit,
human-gated commands. The automation target runs paper/shadow only.

## Documents

- [Master plan](docs/PLAN.md): decisions, model, self-learning, risk and success criteria.
- [Research](docs/RESEARCH.md): primary sources, APIs, settlement rules and market evidence.
- [Evidence](docs/EVIDENCE.md): measured results behind the README summary.
- [Architecture](docs/ARCHITECTURE.md): components, data contracts and the fill/settlement model.
- [Model Card](docs/MODEL_CARD.md): assumptions, features, metrics and change rules.
- [Roadmap](docs/ROADMAP.md): phases, tasks and acceptance gates.
- [Forward lock](docs/FORWARD_LOCK.md): versions, SHAs and the reserved holdout.
- [Commands](docs/COMMANDS.md): complete CLI reference.
- [Deployment](docs/DEPLOYMENT.md): Docker, systemd, schedules and backups.
- [Stations](docs/STATIONS.md): cities, ICAO codes, timezones and settlement traps.
- [Releasing](docs/RELEASING.md): version policy, tags and GitHub Releases.

## Glossary

- **Bracket:** a contract that pays if the daily high/low falls in a temperature range.
- **METAR:** a routine airport weather observation used to settle Polymarket.com markets.
- **CLI:** the NWS Daily Climate Report used by Polymarket US.
- **Nowcast:** an intraday update that uses observations already seen today.
- **PIT:** point-in-time; only data available at the decision instant may be used.
- **Shadow/paper fill:** a simulated fill recorded for evaluation, with no real money.
- **Brier score:** a probability score; lower is better.
- **`p_lcb` / `p_ucb`:** lower/upper confidence bounds used for conservative sizing.

## Principles

- Point-in-time: no feature may use data later than the decision instant.
- The same `SettlementSpec` is used for backtest and production.
- The model is promoted on statistical and economic evidence, not an isolated metric.
- Every trade is tied to `model_version`, `prediction_id` and a data snapshot.
- If there is no edge after costs, the system does not trade.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and checks, and
[SECURITY.md](SECURITY.md) for vulnerability reports. License: [MIT](LICENSE).
