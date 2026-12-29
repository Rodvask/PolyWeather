# Changelog

All notable changes to PolyWeather are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Current-day pricing now blends a point-in-time Open-Meteo ensemble forecast
  with the historical analog rise distribution, anchored to the latest
  observation so grid bias cancels. Migration `0042` stores snapshots in
  `engine_forecasts` and records `forecast_members`/`forecast_at` on
  `engine_event_state`; new settings `ENGINE_FORECAST_WEIGHT` (default
  `0.35`, `0` disables), `ENGINE_FORECAST_REFRESH_MIN` (`60`),
  `ENGINE_FORECAST_MAX_AGE_MIN` (`180`) and `ENGINE_FORECAST_MODEL`
  (`ecmwf_ifs025`). Missing or stale forecasts keep analog-only pricing.
- Predictions record the model's bounds and the separate analog and forecast
  probabilities (migration `0043`), and `scripts/consensus_report.py` compares
  the log loss of analogs, forecast, blend and market.

### Changed

- The documentation states that PolyWeather is in development and that live
  trading is not recommended for now. The README describes both strategies and
  the current dashboard.
- The WebSocket recorder no longer stores full L2 book snapshots, which
  nothing read, and drops `--snapshot-seconds`. Top-of-book quotes and trades
  are unchanged. The retention job drains the existing `wss_book_updates` rows
  within about 30 hours.
- Ensemble forecast snapshots are kept for 30 days instead of 14.
- Compose caps each container's logs at 100 MB, and the engine and recorder no
  longer log every HTTP request.
- Consensus entries now require the model's conservative 90% lower bound
  (`p_lcb`) to reach `ENGINE_CONSENSUS_MIN_MODEL` (default `0.95`), not
  just its raw point estimate, and the default
  `ENGINE_CONSENSUS_MIN_MARKET` rises from `0.90` to `0.93`. Resolved
  predictions showed the empirical model was badly overconfident above
  `0.95` while the market tracked outcomes; entry selection also ranks on
  `p_lcb` and logs it in the order reason.
- Consensus defaults now require a market probability of `0.90` (was
  `0.85`), stake `0.03` of equity per entry (was `0.05`), and cap total
  open consensus exposure at `0.30` of equity through
  `ENGINE_CONSENSUS_MAX_EXPOSURE`. On the Dec 14-17 paper fills three of
  five losses entered below a `0.90` market probability, and a 10% stake
  made one loss erase about ten wins; the lower gate and exposure cap bound
  both a single loss and a cluster of simultaneous losses.

### Fixed

- Caddy starts after a host reboot even when another container comes up first.
  Its pinned address moved from `172.20.0.4`, which Docker could hand out, to
  `172.20.255.250`; `FORWARDED_ALLOW_IPS` follows it.
- `docker/backup.sh --verify` checks tables that still exist; it always failed
  since `settlement_labels` was dropped.
- Engine and feed-probe errors include the exception type, so a timeout no
  longer logs an empty reason.
- `scripts/consensus_report.py` replays the lower-bound gate the engine
  trades instead of the point estimate. Predictions recorded before migration
  `0043` lack the bounds and are left out of the replay.
- The expected-high range on the dashboard weighs the analog and forecast
  distributions by `ENGINE_FORECAST_WEIGHT`; the larger sample no longer
  dilutes the other.
- The dashboard's Strategy page describes the strategy that is running and the
  forecast blend, instead of always showing the `edge` rules.
- The Today status banner no longer shows "Entries paused" for the
  consensus strategy, which the model-vs-market skill gate does not
  govern. Cycle payloads in the admin API now include `strategy`.

## [0.5.0] - 2026-12-18

Closes review gaps across Docker backups, live-mode validation, SELL
accounting, migration locking, DST timestamps, admin error exposure and
dashboard path sanitization.

### Upgrade notes

- Migration `0038` adds `engine_event_state.high_turned` and applies on start.
- New setting `ENGINE_MIN_DROP` (default 1); `0` restores the old entries.
- Migration `0039` adds the `engine_predictions` table and
  `engine_cycles.skill`.
- New settings `ENGINE_SKILL_MIN_N` (default 200, `0` disables the gate) and
  `ENGINE_SKILL_DAYS` (default 14). With the gate on, new installs make no
  entries until enough predictions have resolved.
- Migration `0040` adds `feed_observations`; the container runs a new
  `feeds` process.
- Migration `0041` adds `yes_ask` and `no_ask` to `engine_predictions`.
- New settings `ENGINE_CONSENSUS_BRAKE_LOSSES` (default 3),
  `ENGINE_CONSENSUS_BRAKE_RECENT` (10), `ENGINE_CONSENSUS_BRAKE_DRAWDOWN`
  (0.15) and `ENGINE_CONSENSUS_RESET_AT`.
- `ENGINE_TAKE_PROFIT` now defaults to 0.98 instead of 0.99; set it to 0.99
  to keep the old exit.

### Changed

- Dashboard redesign on the brand palette: an Ink navigation rail, Ink and
  Paper themes with Poly Blue accents, and Archivo (self-hosted, OFL) set
  semi-expanded for headings and large figures, with IBM Plex Sans tabular
  figures for text and tables instead of monospace. Today opens with the
  equity curve drawn as a barograph trace on chart paper, and each bracket
  ladder now reads as a thermometer: hottest bracket on top, a mercury column
  filled from the bulb up to the bracket holding the day's high. Cards are
  flat with hairline borders, pills and chips are borderless, unanchored map
  and city dots are grey, the running max is drawn in the mercury colour, the
  sign-in page uses the Ink chart-paper panel, and the *By city* performance
  table scrolls inside its card.
- Dashboard typography uses self-hosted IBM Plex Sans with tabular numerals
  and sentence-case labels: Today's micro-labels, conditions and ladder
  headers are larger and no longer all caps, the login eyebrow and footer are
  cleaned up, mobile tab labels are easier to read, and the desktop topbar no
  longer repeats the page heading. The light theme moves to a cool slate
  palette with white surfaces and a cobalt accent instead of warm cream tones.
- Today redesigned as a trading desk: an overview band combines equity and
  its curve, today's P&L, exposure, positions, cash, realised P&L and the
  engine status, adapting to the light and dark themes. Below it a horizontal
  city selector keeps the search tidy, fades when more cities are off-screen
  and scrolls the selected city into view, while the two-column workspace
  gives the event sheet and the larger station map room side by side. The
  event sheet promotes the temperature path to an open chart and reorganises
  the conditions, held position and bracket ladder; top edges are now a
  compact ranked list.
- Dashboard layout polish: KPI strips pack into balanced rows with even cells
  and no wrapped labels; Today's equity, opportunities and station map move
  below the ladder on mid-size screens so the ladder keeps its columns; the
  Strategy rule cards form two balanced columns and drop the redundant mode
  KPI; Performance shows P&L by side as a YES/NO comparison table; scrollable
  tables end on whole rows with a bottom fade; and the mobile header and tab
  bar fit without truncation.
- Today opens in a focus workspace: a city rail (held, anchored, all) beside
  the selected city's held position and bracket ladder, with equity, top
  edges and the station map in a side column. An engine status banner
  promotes paused entries, cycle errors and stale data. The All cities view
  is a compact city directory that opens a city's ladder. Dark and light
  themes share the same layout and typography and differ only in colour.
- New `ENGINE_STRATEGY=consensus`: instead of betting the model against the
  market, buy a contract the market already favours (≥ 0.85) when the model
  also calls it near-certain (≥ 0.95) and the ask is at most 0.95; one entry
  per city and day at `ENGINE_CONSENSUS_STAKE` of equity, held to resolution
  or take-profit. On Dec 9–13 predictions at recorded asks the rule won 37 of
  38 events (+8.9% per dollar staked); with a 0.90 model threshold it lost.
  The default stays `edge`.
- A brake stops consensus entries when its own results contradict the
  backtest: 3 losses in the last 10 finished consensus positions, or
  consensus P&L since the reset 15% of the bankroll below its peak. A single
  expected loss among small wins no longer trips it. It notifies once and
  stays on until `ENGINE_CONSENSUS_RESET_AT` is moved past the review.
- Take-profit defaults to 0.98. On the Dec 14–16 consensus positions replayed
  from recorded quotes it earned +9.69 USD against +6.23 at 0.99; stop-losses
  at any level lost money because thin books dip on winners too.

- The engine no longer enters while the temperature is still at the day's
  high: the latest routine METAR must be at least `ENGINE_MIN_DROP` degrees
  below it. Every paper loss so far was entered at the high. In three years of
  November–December history, the high stayed put 98–99% of the time once a
  cooler report followed it, against about 91% at the high, where the market
  also knows the forecast. Today shows such events as **At high**.
- Entries now need the model to forecast better than the market. Scored on
  4,160 bracket readings of 92 events (Dec 9–10), the market's log loss was
  0.20 against the model's 0.33, and 0.14 against 0.22 in the states the
  engine trades, so every "edge" the engine took was a model error. The engine
  records both probabilities every half hour and enters only once the model
  has the lower log loss over `ENGINE_SKILL_MIN_N` resolved predictions.
  Today and Strategy show the comparison as **Model vs market**.

### Fixed

- Dashboard login and client navigation now reject encoded, control-character,
  backslash and protocol-relative `next` paths the same way as the server. The
  pre-paint theme bootstrap moved to an external script so the Content Security
  Policy no longer needs `'unsafe-inline'` for scripts.
- Engine config rejects non-finite floats and fractional or non-finite
  integer settings instead of accepting `nan`/`inf` or truncating decimals.
- Observation freshness and the next-report guard now use the report's
  actual UTC timestamp instead of reconstructing it from local clock minutes,
  fixing DST transition days.
- Database migrations take a session advisory lock so concurrent app
  or migration starts cannot apply the same migration twice.
- A partial exit no longer reopens the opposite side of the same market:
  positions still held during the exiting cycle keep blocking the other side.
- SELL accounting clamps proceeds and allocates fees to the locally held
  shares, so a fill larger than the tracked position cannot book cash or
  realised P&L on shares the position never held.
- Admin API database failures and `/readyz` now return a generic unavailable
  response instead of exposing raw Postgres error text; the detail is logged
  server-side.
- Live mode now requires `POLYMARKET_WALLET_ADDRESS` as documented, refusing
  to start with only the private key.
- Docker Compose now starts the `backup` service by default, so a fresh
  Docker stack records `data_health.db_backup` and can become healthy; the
  in-container backup waits for app migrations before catching up.
- Consensus no longer buys a second bracket of an event after its first
  position closes: a filled consensus entry blocks the event for the rest of
  the day, as the rule and backtest already assumed.
- Finished events are priced once their day has enough late reports
  (`DayTrace.complete`, last report at 22:00 or later) instead of waiting for
  a 23:30 report that hourly stations never publish, so those days no longer
  remain `stale_obs`.

- Consensus entries size from the ask levels actually consumed instead of the
  `ENGINE_CONSENSUS_MAX_PRICE` cap. With equity near $48 a 10% stake bought
  4.90 shares at the cap and skipped every entry as below the 5-share minimum,
  even when the real ask qualified.

- Predictions now learn their outcome after the event leaves Gamma's
  listings: the engine fetches events with unresolved predictions by id.
  Before, only brackets that closed while the rest of the day still traded
  were scored (15 of 47 events on Dec 12), which made the **Model vs market**
  comparison look better than it was and kept the skill gate from filling.
- `scripts/feed_latency_report.py` reads bracket tokens from Gamma again (the
  market column was empty since Dec 9) and adds `no@feed`, the price of NO on
  the old high's bracket when a feed first showed the new high.

### Added

- The Strategy page shows the consensus brake status, how many finished
  positions it reviewed since the reset, and the losses that tripped it.
  `make reset-consensus` moves `ENGINE_CONSENSUS_RESET_AT` to now and restarts
  the Docker app, and `healthcheck` reports paused entries as a warning.
- On a small account, a consensus entry that misses the exchange minimum at
  its stake fraction uses the remaining event cap to buy the minimum instead
  of skipping the trade.
- The feed probe records a `data_health` heartbeat per high-frequency source
  (`feed_fmi`, `feed_jma`, `feed_nea`), and `healthcheck` warns when one stops
  publishing.
- `scripts/consensus_report.py` defaults its thresholds to the active
  `ENGINE_CONSENSUS_*` settings and compares the ask directly with
  `max_price`, so asks exactly at the limit are no longer dropped.
- Predictions record the ask of both sides, and `scripts/consensus_report.py`
  replays the consensus rule on every resolved bracket, over nearby
  thresholds and against the engine's own consensus fills.

- A probe of high-frequency station feeds (FMI 10-minute data for Helsinki,
  JMA AMeDAS for Tokyo-Haneda) records when each reading and each METAR first
  appears; `scripts/feed_latency_report.py` shows whether they report a new
  daily high before the METAR and before the market moves.
- The feed probe also reads Singapore's NEA 1-minute temperature at Changi
  Meteorological Station for WSSS. DWD (Munich) and IMGW (Warsaw) were checked
  and left out: they publish 30-45 minutes after the observation.
- One-button releases: **Actions → Prepare release** picks the next version
  from the changelog, cuts the release section and opens a
  `chore(release): vX.Y.Z` pull request; merging it tags and publishes the
  release (`docs/RELEASING.md`).

## [0.4.0] - 2026-12-09

The first day of paper trading showed where the engine lost money: it bought
on reports 30–60 minutes old just as faster feeds moved the market. This
release stops those entries, adds trade notifications, and rebuilds the
dashboard around risk and reward.

### Upgrade notes

- Migration `0037` adds two columns to `engine_event_state` and applies on
  start; no data is removed.
- New optional setting `ENGINE_REPORT_GUARD_MIN` (default 5).
- `ENGINE_MAX_EVENT_FRACTION` now defaults to 0.10 (was 0.25); set it in
  `.env` to keep the old limit.

### Added

- Releases are published by `.github/workflows/release.yml` when a `vX.Y.Z`
  tag is pushed: tests, packages, notes from this changelog
  (`make release-notes VERSION=X.Y.Z` previews them) and grouped pull requests.
- CI checks commit subjects and pull request titles against the Conventional
  Commits rules in `CONTRIBUTING.md`; `make hooks` enables the same check and
  a commit template locally. Dependabot commits follow the same format.
- Trade notifications: every fill, settlement and daily-loss-limit pause is
  posted to `TRADE_WEBHOOK_URL` (Discord/Slack) and/or Telegram
  (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) without delaying the cycle.
- Today shows the market-implied probability (`Mkt %`) next to the model's
  and flags brackets and events where they disagree by 25 points or more.
- Performance has a trade journal (entry probability, price, exit route,
  P&L per position) and a calibration table of our own closed trades by
  entry probability (`/api/v1/journal`).
- Today has an Opportunities panel (best edges on anchored days), a world map
  of the stations by state, a temperature chart per city with today's METARs
  and the p10–p90 outlook of the final high, model-versus-market bars, and a
  countdown to the end of each local day (migration `0037`).
- A Strategy page explains the active configuration in plain English and
  lists every configuration change over time (`/api/v1/strategy`).
- Performance separates realized equity from equity marked at the best bid,
  and computes drawdown on realized equity.
- Light theme (follows the operating system, toggle in the header),
  self-hosted Inter and JetBrains Mono fonts, a mobile layout with a bottom
  tab bar, and automatic refresh every 30 s with an "updated X ago" indicator.
- Positions shows open positions as cards (price track with entry, bid and
  model value, max profit against max loss, station weather and time left)
  and a risk/reward summary: win rate, average win against average loss,
  profit factor and the break-even win rate. History is grouped by day with
  the exit route of every position.
- Orders groups orders by day with daily totals, shows the signal behind each
  order as chips (model p, lower bound, edge or exit route), a signed cash
  flow, full details on click, and stacked cards on mobile.
- Today keeps the city filter in the URL (`/?city=London`); position cards
  and order details link to their city on Today.
- Today is tidier: brackets far below 1% fold into one expandable row,
  model and market share one aligned column, prices never truncate, event
  cards in a row have equal heights, and the Opportunities table, overview
  row and filter toolbar line up.

### Changed

- The README explains the strategy with a worked example and a flow diagram,
  shows the dashboard, and covers quick start, configuration and going live.
- `ENGINE_MAX_EVENT_FRACTION` defaults to 0.10 (was 0.25), so one city and
  day can use at most 10% of equity while paper results accumulate.

### Fixed

- Exits no longer sell a position in dust: a partial sell below the exchange
  minimum or $1 waits for more depth; selling the whole holding is always
  allowed.
- The engine no longer enters a position from shortly before the next routine
  METAR is due until that report arrives (`ENGINE_REPORT_GUARD_MIN`, default
  5 minutes). Most losing paper trades were bought in that window, on a
  report 30–60 minutes old while the market already reacted to the new one.
- The Today map no longer shows a city's unused alternate station (Denver's
  KBKF) as "No data".
- Half-hourly METARs that the IEM archive labels "speci" (the :20/:30
  reports of most non-US stations) now count as routine reports, so the
  station history used by the model is complete. Genuine SPECIs, scattered
  across the hour, are still excluded.
- The engine adds to a position only after a new observation arrives;
  previously it could buy the same contract every cycle on unchanged
  information up to the event cap.
- The dashboard could briefly show $0.00 equity and a −100% drawdown: it read
  the placeholder row of the cycle in progress. Unfinished cycles are now
  ignored, and placeholders left by a crashed cycle are removed.

## [0.3.0] - 2026-12-09

PolyWeather is now a trading engine instead of a research pipeline. The
forecast-based daily model lost to the market; the engine trades only once a
day's high is anchored by what airport observations have already shown.

### Upgrade notes

- Take a `pg_dump` before upgrading: migration `0035_drop_research.sql`
  permanently drops the research tables (predictions, models, drift, shadow
  decisions, forecasts, labels, Data API, REST books and price history).
- Review the new `ENGINE_*` settings in `.env.example`; paper mode needs no
  other setting. Set `POLYWEATHER_DOMAIN` for HTTPS on your own domain.
- The collector loop, shadow scheduler and all research commands and make
  targets are gone; `make engine`, `make wss` and `make docker-up` replace
  them. Reinstall the systemd units with `deploy/install-systemd.sh`.

### Added

- Observation-driven engine (`scripts/engine.py`, `src/polyweather/engine/`).
  Every cycle it refreshes the daily-high catalog for every Polymarket.com city
  that settles on routine METARs, records new METARs, and prices each bracket
  from the station's own history: the empirical distribution of how much the
  high still rises from the same time of day, season and gap to the running
  maximum, with a 90% Wilson lower bound.
- Entry rules: buy YES or NO when the model probability is at least
  `ENGINE_MIN_PROB`, the conservative edge after the taker fee is at least
  `ENGINE_MIN_EDGE`, and the day is anchored (`ENGINE_MAX_OPEN_TAIL`).
  Quarter-Kelly sizing with per-order, per-event and total caps and a daily
  loss limit.
- Position management: fair-value exits when the bid pays more than the model
  value, take-profit at `ENGINE_TAKE_PROFIT`, adds while the edge holds, a
  re-entry cooldown after a sell, and settlement from Polymarket's resolution.
- Paper executor (default) and a live executor through the official
  `polymarket-client` SDK (`live` extra). Live requires `ENGINE_MODE=live`,
  `ENGINE_LIVE_CONFIRM=I-UNDERSTAND-REAL-MONEY` and wallet credentials;
  `make halt` / `make resume` stop and restart new orders.
- Trading dashboard with Paper/Live modes: Today (per-event bracket ladders
  with model probability, YES/NO books and positions), Positions, Orders,
  Performance and System.
- Engine tables `engine_accounts`, `engine_cycles`, `engine_event_state`,
  `engine_orders` and `engine_positions` (migrations `0034`, `0036`).
- The WSS collector records L2 book deltas (`wss_book_updates`) with 30 h
  retention, alongside 8-day `quote_ticks`/`trade_ticks`.
- Docker deployment terminates TLS with Caddy for `POLYWEATHER_DOMAIN`; extra
  host-specific sites go in untracked `docker/sites/*.caddy`.
- PolyWeather brand: mark, logos, favicon and social preview in
  `assets/brand/` with usage rules in `docs/BRAND.md`; the dashboard and README
  use them.
- Contributor workflow for the open-source release: issue and pull request
  templates, Dependabot, and host-specific deployment kept out of the repo.

### Changed

- Deployment (Docker supervisord/crontab and systemd) runs engine, WSS
  recorder, admin, health, IEM backfill, prune and backup only.
- The WSS recorder tracks the current local day's highest ladder of every
  trading station.
- The healthcheck checks METAR freshness per tracked station, WSS quotes and
  the latest engine cycle per mode.
- Backups dump the database only; Compose requires `POSTGRES_PASSWORD`.

### Removed

- Forecast collectors, the ensemble/nowcast models, calibration, model
  registry and promotion, drift, challenger, forward-lock epochs, evidence
  gates, the shadow pipeline, settlement labels, Data API, REST book and price
  history collectors, with their scripts, tests, docs and systemd units.
  Migration `0035_drop_research.sql` drops their tables.

### Security

- The admin console uses a signed HttpOnly session, a login rate limit keyed
  on the real client behind Caddy, and supports a read-only database role
  (`ADMIN_DATABASE_URL`).

### Notes

- Research changes merged after 0.2.0 (forward epochs, calibration A/B, drift
  multipliers, Gate G1/G2 audits) were never released and were removed by the
  cutover; they remain in the git history before
  `bfdfdb5`.
- No live order has been sent yet; paper results decide when live starts.

## [0.2.0] - 2026-11-12

Research and paper-trading release: Polymarket Protocol V2 dual-read, new
historical data sources, capital-path stress diagnostics, execution capacity
controls, and stronger point-in-time and operations checks.

### Added

- Capital-constrained walk-forward harness:
  `benchmark_closed.py --economic-walk-forward` compounds the selected trades
  chronologically. All trades on a target date share that date's budget equally
  and settle together; the next date sees the resulting bankroll, so the result
  does not depend on an arbitrary station order. Costs are already embedded in
  each `Trade`. Options: `--walk-forward-bankroll` (default 1,000) and
  `--walk-forward-fraction` (default 0.1). Unconstrained 2026-11-02→08 the
  baseline ends at 478.2969 (−52.17%) and the nowcast at 1,764.1489 (+76.41%);
  both have only 7 traded dates, so annualized Sharpe is `nan` (minimum 30).
  These are portfolio-level paths: the baseline spreads the daily budget across
  ~4.9 stations/day and the nowcast across ~1.4, so the gap is partly exposure
  concentration, not per-trade edge. The maximum percentage drawdown is tracked
  independently of the absolute drawdown, and zero-cost trades are skipped.
  This is a harness, not a multi-week validation.
- Sequential risk halts for the capital path:
  `--walk-forward-max-daily-loss` and `--walk-forward-max-drawdown` halt after a
  settled day breaches the fraction and never trade the next date. The daily
  gate uses the settled daily return; the drawdown gate uses peak-to-current
  equity. With daily 0.10 and drawdown 0.20, the baseline halts after day 1 at
  900.0000 and the nowcast after day 6 at 1,712.7348, both `daily_loss_limit`
  (drawdown did not bind). A drawdown-only run at 0.05 halts both at the same
  points with `drawdown_limit`, confirming that path end-to-end.
- Stale-quote scenario inside `--economic-stress`: `EconomicRow` carries
  `price_age_min`, and rows older than `--max-price-age-min / 2` are dropped
  before `walk_forward_bankroll`, without perturbing outcomes or capital.
  2026-11-02→08 at a 30-minute gate (15-minute threshold): baseline dropped 0,
  final 478.2969 (34 trades / 0 wins); nowcast dropped 1, 9 trades / 7 wins,
  final 1,767.9288 (base 10 / 8, 1,764.1489). This does not close the full
  scenario matrix.
- Capital-path stress proxies: `benchmark_closed.py --economic-stress`
  perturbs the selected rows and reuses `walk_forward_bankroll` instead of
  adding a second simulator. These are four scenarios across three proxy
  families: stale/API (`drop_latest_date`, `api_gap`), forecast-bust
  (`invert_outcomes`) and capacity/liquidity (`halve_budget`); this does **not**
  close the full six-scenario matrix. Unconstrained 2026-11-02→08: base baseline
  478.2969 / nowcast 1,764.1489; drop latest 531.4410 / 1,712.7348; API gap
  531.4410 / 1,678.1682; invert 832,572.4443 / 632.3911; halve 698.3373 /
  1,353.7340. The baseline API-gap final equals drop-latest only because every
  baseline day loses the same 10%; the nowcast differs (1,678.1682 vs
  1,712.7348), proving the middle-date removal is distinct. Baseline inversion
  is an all-34-wins
  arithmetic upper bound (83,157% ROI), not a plausible forecast; the nowcast
  inversion at 632.3911 is the useful downside.
- Economic P&L diagnostics: `benchmark_closed.py --economic` reports
  `max_drawdown` from a daily P&L series (trades from the same target date are
  summed first, so station ordering cannot change the drawdown) and a
  date-cluster percentile bootstrap (`--bootstrap-seed`, 2,000 resamples).
  Brackets on the same target date are resampled as one cluster, so the interval
  does not treat correlated station outcomes as independent. On 2026-11-02→08
  (35 events, 15:00, lag 900 s, +5¢, fee 5%) the nowcast P&L CI is
  [−0.5066,+4.9146] with seed 20261111 and [−0.5750,+4.8568] with seed 7;
  both include zero. The baseline CI is [−2.7898,−2.1452] / [−2.7903,−2.1553].
  Seven dates make the interval seed-sensitive; this is a diagnostic, not
  executable edge and not a walk-forward validation.
- Relative-value research report: `src/polyweather/execution/relative_value.py`
  implements the conservative `YES_k + NO_j` payoff (`1 + p_lcb_k - p_ucb_j`),
  mirrored NO ask (`1 - yes_bid_j`), both taker fees and binding capacity.
  `scripts/relative_value_report.py` (`make relative RUN_ID=<id>`) applies the
  same PIT/book checks as the NO diagnostic, groups strictly by persisted
  `event_id` (v1/v2 ladders cannot mix), and skips predictions without an event
  identity. PIT runs 327–331 (2026-11-11): 9 candidates across 48 pairs; this is
  research, not an order path and not executable edge (labels pending, tiny
  depth).
- Operations dashboard: `scripts/ops_dashboard.py` (`make dashboard`,
  `polyweather-dashboard.timer` every 15 min) renders a read-only,
  self-contained `artifacts/dashboard/latest.html` + `.json` with health/real
  age, core table coverage, latest timestamps and quote/book/receipt gaps.
- Point-in-time leakage audit: `scripts/leakage_audit.py` (`make leakage`)
  validates persisted prediction runs and their bracket/shadow quotes against
  `as_of` (cutoff order, local nowcast cutoff, station-local day end, and quote
  timestamps). 42 runs / 2,244 bracket predictions: 0 violations. Unit tests
  cover DST-aware day ends, future cutoffs, and post-close runs.
- Historical event discovery for 2025+ backfills: `backfill_closed_events.py
  --discover` walks Gamma's closed `weather` listing with a start-date window,
  filters daily temperature titles, and takes the target day from the slug, using `endDate` for the missing/stale year and as an unparseable-slug fallback.
  This bypasses legacy slug changes (`jan-22`, `jan-23-25`, `jan-26-2024`,
  `new-york-city`) that canonical probes miss. January 2025: 19 events / 133
  markets / 19,952 price points; January rerun inserted 0. 2025 highest (listing-discovered):
  853 events / 5,970 markets / 1,385,538 points, 0 failures; all 5,970
  yes-tokens have price rows at 15 min. A target-date regression (NYC May 12
  with `endDate` May 13 12:00Z) aligned the target to the slug day and added
  672 points in the correct window; the full rerun inserted 0.
- Legacy weather slugs are now accepted by `build_event_catalog` when an
  event `endDate` is present: abbreviated months, missing/stale years,
  trailing variants (`jan-23-25`), and `new-york-city` → `nyc`. Canonical
  parsing is unchanged. Historical backfills also no longer write a
  `closed_events` data-health row (their lag is not live freshness).
- Historical data-quality audit: `scripts/data_quality_report.py` counts
  catalog errors, price coverage/fidelity, snapshot revisions, label coverage,
  local-date mismatches and DST events. 2025: 5,970 tokens with 0 missing
  prices (all 15 min), no snapshot revisions, 4,366 labels covering 33/33
  catalogs on labeled stations; 352 catalogs remain invalid (321 historical
  London °F-vs-°C unit mismatches, 320 empty ladders, 47 unsupported labels, 3
  ladder-shape errors), plus 21 `endDate` close-time boundaries outside the station-local target day; target dates align with the slug.
- Polymarket Data API v2 historical feeds: `src/polyweather/data/data_api.py`
  has cursor-based `/v2/trades` and `/v2/activity` clients (429/503 retries,
  `Retry-After`, absolute URLs for injected test clients). Migration 0021 adds
  `data_api_trades` and `data_api_activity`, keyed by a stable identity hash so
  enrichment changes and reruns do not duplicate rows. `scripts/backfill_data_api.py`
  backfills condition-level taker trades and wallet-anchored activity. Smoke
  2026-08 Miami: 1,902 trades / 244 wallets / 1,902 transactions, 62 activity
  rows for 10 wallets; rerun inserted 0. Timestamps are block seconds (1 s);
  449 trades share a second. Kept separate from `trade_ticks` because the Data
  API `side` is wallet-side, not aggressor-side.
- HKO daily-temperature support: `src/polyweather/data/hko.py` reads the
  `CLMMAXT`/`CLMMINT` Open Data CSV, rejects `***`/`#` incomplete rows, and
  `scripts/backfill_hko.py` writes idempotent `source=hko` settlement labels.
  Smoke 2026-09: 60 labels (30 highest + 30 lowest); rerun inserted 0. HKO
  returns only headers for unpublished months (2026-10/11), so this is a
  historical backfill, not a live collector.
- Polymarket Protocol V2 dual-read: `polyv2-...` slug parsing (including
  `atomic`), version-scoped Gamma slug lookup, `positionIds`/`version`/
  `feeSchedule`/`resolutionStatus` parsing, dual `version=v1`/`version=v2`
  discovery, version-aware catalog/WSS/book collection/storage, V2
  `resolutionStatus` in settlement audits, and smoke scripts that assert the
  native loader's `market_version=v2` and selected position ID. Live audit
  2026-11-12: 206 current/future events / 2,267 markets (1,903 v1 + 364 v2),
  0 ladder or metadata anomalies. Current V2 CLOB books are empty, so
  executable liquidity remains v1 until Polymarket seeds V2.
- KBKF settlement support and expanded 270-event sample: `KBKF` (Buckley SFB)
  is now in the station registry with 26,888 IEM METAR reports, 2,050 daily
  labels and 40,876 Previous Runs rows; `catalog` resolves it from
  `resolutionSource`, `backfill_labels.py`/`backfill_previous.py` accept it,
  and `benchmark_closed.py` builds its station map from `all_stations()`.
  Its `resolutionSource` is Weather Underground, but its METAR labels matched
  all 38 KBKF market winners and all 38 KBKF event dates have labels.
  The clean window 2026-09-15→11-08 has **275/275 checked** settlement
  matches, **0 station mismatches**, and **270** eligible nowcast events
  (38 KBKF baseline; 37 pass the nowcast filter; 5 skipped: 4 stale and 1 without a 15:00 market ladder, KBKF 2026-09-17). At 15:00: Brier **0.2349** vs market
  **0.2902**, log loss 0.5223 vs **0.5194**, top-1 **85.2%** vs 77.4%, RPS
  **0.1514** vs 0.1602, ECE **0.0185** vs 0.0104, slope **1.4065** (fails
  0.85–1.15). Market-entropy mid (n=90): 0.2348/0.5166/0.1491 vs market
  0.3485/0.6142/0.1922 (Brier delta CI [−0.2108,−0.0227]); high (n=89) and
  low (n=91) Brier CIs include zero; high's nowcast point estimates are lower
  on all three but not significant, while the market wins low's Brier/log loss/RPS. **Not uniformly station-robust:** KBKF n=37 supports on
  Brier/log loss (0.3302 vs 0.4414; 0.6767 vs 0.7948), KDEN n=17 supports
  (0.2103 vs 0.4592; 0.5580 vs 0.7989), KMIA supports (0.1140 vs 0.2187;
  0.3451 vs 0.4100), KHOU is mixed (0.2241 vs 0.2270; 0.4488 vs 0.4066), and
  KLAX/KSEA lose log loss (0.2136 vs 0.1057; 0.9667 vs 0.8783). The original
  161-event benchmark remains the G2 headline; this expansion is nested and
  post-hoc, not independent validation. The August 2026 extension (225
  events, 583,752 points) remains **rejected** after audit: 14/439 winner
  mismatches are independent of the station registry; it is not used.
- Nowcast ladder temperature-scaling diagnostic: `LadderTemperatureCalibrator`
  fits one positive temperature on complete prior ladders by minimizing mean
  log loss (grid 0.40–2.00), and `benchmark_closed.py --nowcast-temperature`
  reports in-sample and walk-forward scaling. On the 270-event post-hoc sample
  it selects 0.70/0.75 for 236 events and 1.00 for 34; walk-forward Brier
  **0.2277** (base 0.2349), log loss **0.4741** (base 0.5223; market 0.5194),
  RPS **0.1426** (base 0.1514), ECE **0.0056** (base 0.0185), slope **1.0115**
  (base 1.4065), top-1 85.2%. In-sample T=0.75 gives
  0.2260/0.4656/0.1414/0.0038/1.0019. Date-cluster bootstrap (2,000)
  temperature-vs-base deltas: Brier **[-0.0154,+0.0010]** (includes zero), log
  loss **[-0.0763,-0.0176]**, RPS **[-0.0150,-0.0020]**. **Not promotion:**
  post-hoc and not station-uniform (KSEA Brier 0.5152 vs 0.4968; log loss
  0.9931 vs 0.9667; ECE 0.0248 vs 0.0185; slope 0.791 vs 1.106; high
  market-entropy tercile worse; late half CIs include zero; per-station T is
  worse pooled at 0.2390/0.5129 and is not adopted); forward A/B is missing.
  Tests cover the calibrator, prior-only selection and grouped output.
- NBM previous-run lead1 baseline: `backfill_previous.py` ingested 7,630
  `ncep_nbm_conus` rows (5 stations × 763 days × highest/lowest,
  2024-10-08→2026-11-09) into `previous_daily_forecasts`; values are stored in
  °C and converted to °F by `training_samples`. On the 161 closed highest
  events at cutoff 06:00, `benchmark_closed.py --model ncep_nbm_conus` scores
  Brier **0.7068**, log loss **1.5617**, top-1 **42.2%**, RPS 0.6348, ECE
  0.0178, slope 1.2531. This improves on GFS lead1 (0.7783/1.7392/33.5%/
  0.7106) but **still loses to the market** (0.5549/1.0598/57.8%/0.3654), and
  the slope fails the 0.85–1.15 gate.
- Persistence baseline builder (`scripts/build_persistence_baseline.py`):
  10,440 derived previous-day rows (5 stations × 2 statistics × 1,044 target
  days, 2024-01-02→2026-11-10) stored as `model='persistence'` with
  `source='derived_persistence'`; labels use the same
  `source='metar_routine'` / `input_source='iem_asos'` selection and
  latest-revision ordering as `training_samples`. The prior-day label is
  assumed available at local midnight. On the same 161 closed highest events at cutoff 06:00 it
  scores Brier **0.8778**, log loss **2.1405**, top-1 **19.3%**, RPS 1.0489,
  ECE 0.0103, slope 0.7686, MAE 3.64°F. It is the weakest baseline and is
  **not promoted**; `benchmark_closed.py --model persistence`.
- Student-t residual model with EWMA bias state
  (`src/polyweather/models/student_t.py`, `benchmark_closed.py
  --distribution student_t`): `observed = forecast + bias + scale·T(df)`,
  df 5, 180-day EWMA bias, unweighted scale over all prior residuals,
  month-specific/pooled groups, min 60 samples, and an `as_of` cutoff that
  excludes the target/future labels. On the full 161 closed highest events,
  GFS lead1 scores Brier **0.7670**, log loss **1.7005**, top-1 **34.8%**,
  RPS 0.7206, ECE 0.0134, slope 0.9127; NBM lead1 scores
  0.7244/1.5953/36.7%/0.6656, ECE 0.0075, slope 1.0188. The config was
  selected on the first half (68 events) by log loss under a 0.85–1.15 slope
  gate; the 93-event second half is the **only blind result**: GFS empirical
  0.7899/1.7985/32.3%/0.7410, ECE 0.0183, slope 0.9989; GFS t
  0.7855/1.7883/35.5%/0.7671, ECE 0.0129, slope 0.8344; NBM empirical
  0.7053/1.5568/45.2%/0.6230, ECE 0.0296, slope 1.3468; NBM t
  0.7393/1.6417/33.3%/0.6616, ECE 0.0125, slope 1.1291; market
  0.5415/1.0563/59.1%/0.3692. GFS t vs empirical: ΔBrier −0.0044, Δlog loss
  −0.0102, Δtop-1 +3.2 pp, ΔRPS +0.0261; its 0.8344 slope fails. NBM t vs
  empirical: +0.0340/+0.0849/−11.8 pp/+0.0386; its 1.1291 slope passes. On
  the full sample, GFS t improves Brier/log loss/top-1/ECE versus GFS
  empirical, and both slopes pass, but loses RPS; NBM t loses
  Brier/log loss/top-1/RPS and only improves ECE/slope. Not promoted. EMOS
  remains blocked by the absence of a historical ensemble archive
  (`forecast_runs` starts 2026-11-10).
- Blend regime-stability report: `benchmark_closed.py --blend-group regime`
  groups the walk-forward blend by market-entropy terciles (q1=0.2419,
  q2=0.7425; n=42/42/41). The split is exploratory/post hoc (thresholds use
  all rows), so the report adds a date-cluster bootstrap (2,000 resamples).
  Blend Brier/log loss/RPS is 0.0035/0.0512/0.0025 in low entropy,
  0.1313/0.3214/0.0855 in mid, and 0.4141/0.7867/0.2717 in high; nowcast is
  0.0245/0.1542/0.0240, 0.1298/0.3496/0.0946 and 0.4462/0.9092/0.3104;
  market is 0.0011/0.0240/0.0007, 0.2874/0.5256/0.1616 and
  0.4900/0.8744/0.3001. High entropy: blend is lower on all three, but the
  Brier delta CI includes zero vs market [−0.1480,+0.0010] and nowcast
  [−0.0778,+0.0141]. Mid: blend beats market on all three and nowcast on log
  loss/RPS, while nowcast Brier is slightly lower (0.1298 vs 0.1313; CI vs
  nowcast [−0.0282,+0.0296]). Low: blend beats nowcast but loses to market
  (CI vs market [+0.0016,+0.0031]). The report is descriptive and
  non-executable (L1 last trade); it is not a production adoption. Tests cover
  entropy grouping, the tercile output and date-cluster bootstrap.
- Logit model-market blend evaluation in `benchmark_closed.py`
  (`--blend-weights`): 157 closed events, 2026-10-04→11-08, max price age 30.
  Nowcast Brier 0.2010 / log loss 0.4704 / RPS 0.1410; weight 0.5
  **0.1801 / 0.3753 / 0.1141**, ECE 0.0147, top-1 0.8854; market
  0.2562 / 0.4598 / 0.1471. The median-date split keeps 0.5 better than both
  inputs on Brier/log loss/RPS. Walk-forward selection (only prior events,
  min 30 history, Brier objective) is out of sample: n=125, blend Brier 0.1811,
  log loss 0.3832, RPS 0.1187 vs same-target nowcast 0.1982/0.4675/0.1417 and
  market 0.2576/0.4715/0.1530; ECE 0.0137 vs 0.0193/0.0061, top-1 0.8880 vs
  0.8560/0.8000; 0.5 selected in 113/125 and 0.25 in 12. Grouping
  (`--blend-group station|month`) shows station-level log loss/RPS wins in
  5/5 and Brier wins in 3/5 (KDEN 0.2385 vs nowcast 0.2103; KMIA 0.0868 vs
  0.0831); both months beat both inputs on Brier/log loss/RPS. It is **not
  adopted**: the market ladder is L1 (normalized last trade) and
  non-executable; historical L2 and fees/spread are absent, and the 2026
  closed sample is not blind.
- Rolling calibration-window support in both walk-forward evaluators:
  `calibration_window` keeps dated pairs inside the last N days, excludes the
  target date, and treats `--calibration-window-days=0` as the expanding
  window. The current-label 3-model ablation (n=6,704) gave 365 d Brier 0.7341
  vs 0.7345 expanding, log loss 1.5704 vs 1.5709 and ECE 0.0030 vs 0.0032, so
  the default remains expanding and the option is not adopted. The existing
  `epsilon=1e-6` clipping before renormalization is unchanged.
- First settled forward score for 2026-11-10: 110 primary brackets, Brier
  0.0188, top-1 0.900; only 15 **two-sided** market-quoted brackets, model Brier
  0.1153 vs market 0.0959 (skill -0.2015). Most stored books are one-sided;
  the NO book is complementary and cannot supply an independent mid. One
  target, no edge. Persisted in
  `artifacts/forward/forward-score-2026-11-11.json`.
- Production-nowcast regime diagnostic: `benchmark_closed.py --nowcast-group
  regime` groups the 157 closed nowcast events by market-entropy terciles
  (q1=0.2365, q2=0.7784; n=53/52/52) with a date-cluster bootstrap. Mid:
  nowcast Brier 0.1299 vs market 0.2906 (delta CI [-0.2541,-0.0657]) and
  better log loss/RPS. High: Brier 0.4525 vs 0.4818 but CI includes zero
  [-0.1223,+0.0627], with worse log loss/RPS. Low: 0.0241 vs 0.0010 (CI
  [+0.0192,+0.0275]); market wins. The edge is mid-regime and not uniform;
  exploratory, not a production claim. The later post-hoc 270-event expansion
  with KBKF does not confirm low (Brier CI [-0.0065,+0.0353] includes zero) and
  is not uniformly station-robust; the 157-event result remains the primary G2
  diagnostic.
  Tests cover the grouped output and bootstrap.
- `scripts/forward_coverage.py` now reports `market_prices`, `book_quotes`,
  `books_missing`, `books_one_sided` and `books_two_sided` per target without
  reading labels or computing metrics. On 2026-11-10 (all 18 runs): 1,012
  predictions, 762 market prices, 416 book quotes, 121 missing books, 475
  one-sided and 416 two-sided; only two-sided books can produce a mid.
- `scripts/forward_microstructure.py` reports the L2 book at each station's
  forward decision cutoff: visible depth, raw depth at the limit, per-level
  100-share fill, and policy capacity (10%/25% of visible depth capped by depth
  within 2 ticks of mid) under the tick-floored `probability_lcb` limit.
  `paper_fill_asks` now retains its per-level fills for audit. First 2026-11-10
  highest run: 55/55 fresh books, one raw-depth bracket (KSEA `54-55°F`, 234.84
  shares at limit) but **0 deployable capacity** because mid 0.412 and no asks
  within 2 ticks of mid; no missing/stale. The `lowest` audit remains stale at
  cutoff.
- Unified `polyweather.target` for the complete paper/shadow automation, with
  `make status`, `make stop` and `make restart`; all units are `PartOf` the
  target so the control plane can be managed as one group.
- `make verify-units` and CI render the user units in an isolated XDG root and
  validate them with `systemd-analyze`.
- The installer migrates legacy per-unit boot symlinks to the target and
  restarts the target so changed unit files apply on upgrades.

### Changed

- NautilusTrader is pinned to `2.0.0rc9` (released 2026-11-10), verified with
  the full test suite, the v1 weather loader, a v2 canary loader and the WSS
  smoke. rc9 adds Polymarket Protocol V2 data/execution/resolution and fixes
  binary-option expiry replay, stale matching-engine instruments, IOC/FOK
  resting orders and L1 slippage limits. V2 is now supported across slug
  parsing, discovery, catalog, WSS/book collection, storage and metadata
  audits; the native loader selects the correct V2 position ID. Execution
  remains v1-gated only because current V2 CLOB books are empty, not because
  the application rejects V2.
- The collector loop now runs `collect.py --kind both` every 240 s on a fixed
  cadence, so `lowest` L2 books are captured on the same schedule as `highest`
  instead of only during the 12:00 shadow cycle. The cadence is anchored to the
  previous due time, so a ~12 s collection no longer pushes the next run past
  the 300 s freshness limit; overruns skip the missed slot instead of bursting.
  After restarting the daemon, live cycles started at 16:05:40 and 16:09:40
  local (exactly 240 s apart), each with 110 books (55 highest + 55 lowest) and
  0 failures. Cutoff validation is still pending.
- `OrderPolicy` now enforces actionable capacity in `plan_buy_order`: quantity
  is capped to `max_depth_fraction` (default 10%) of visible depth and to depth
  within `max_impact_ticks` (default 2) of mid, then must still meet
  `min_order_size`. Production callers pass `best_bid`; shadow and preflight
  config hashes include the policy. Shadow logic is now `logic_version=3` and
  preflight `logic_version=5`. The 2026-11-10 KSEA raw-depth bracket (228-tick
  spread) would be rejected.
- `docs/ROADMAP.md`, `docs/ARCHITECTURE.md`, `docs/MODEL_CARD.md` and
  `README.md` document the first forward score and the capacity policy.

### Fixed

- Clean-checkout release verification: pytest now adds the repository root to
  `sys.path`, so `uv run pytest` resolves the `scripts.*` modules used by the
  test suite instead of relying on `python -m pytest` from the checkout.
- During the v1→v2 overlap, `select_preferred_catalogs` now keeps exactly one
  ladder per station/date/statistic. V1 remains the fallback until V2 covers at
  least 25% of its markets with open two-sided Gamma books (minimum two); then
  the protocol with more two-sided markets wins, with `liquidityNum` as the
  tiebreak. A V2-only ladder is always accepted, and a single seeded V2
  bracket cannot displace V1. `predict_brackets`, `benchmark_closed` and
  `audit_settlement_alignment` consume it. Live check 2026-11-12: the shortlist
  inference went from **12 to 10** catalogs, removing the duplicate KMIA v1/v2
  highest and lowest ladders. Historical selector impact is nil in the known
  windows: all 180 (Oct 4→Nov 8) and all 275 (Sep 15→Nov 8) closed highest
  catalogs are v1, so the 180/180 and 275/275 audits and the 180-event
  benchmark are unchanged.
- `observed_so_far_f` now enforces the point-in-time window
  (`local_day_start <= observed_at_utc < local_cutoff`) in the feature layer,
  not only in the storage query. A cache/store returning a later METAR can no
  longer leak the settlement outcome into the nowcast; regression test covers
  a report exactly at and after the cutoff and one from the previous day.
- `shadow_fills` no longer treats a one-sided floor-price ask as executable
  liquidity: at `book_observed_at` it now requires a two-sided uncrossed YES
  book plus point-in-time `accepting_orders=true`/`closed=false` (optional
  `--max-spread-cents`). It validates positive best-level sizes, and the
  summary now reports `decisions`/`executable_books` instead of the misleading
  `books=len(decisions)`. The 2026-11-11 run-328 100-share @0.001 “BUY” was a
  one-sided phantom; the corrected 110-row audit has 85 one-sided rejections,
  25 `no_fill` and **0 BUY**.
- `forward_microstructure` now reports a station cutoff in the future as
  `future_cutoff` and consumes no book for it, instead of loading the latest
  current book and treating its negative age as usable.
- Timer units no longer `Requires=` their services, which made every service
  run immediately when the target started instead of waiting for its schedule.
- Labels refresh after each US regional day close (06:15/07:15/08:15 UTC) with
  08:45/09:15/09:45 retries; early labels are provisional. The forward score
  runs at 09:00 using the live AWC post-close routine METAR (refreshed by the
  score service itself), with 09:30/10:00 retries for IEM/label latency; it no
  longer treats a pre-confirmation label as final, and the old 08:30 score is
  retracted.
- The NWS CLI collector runs hourly. The scorer defaults to the latest
  settlement day complete in every shortlist timezone rather than UTC
  yesterday, avoiding a false degraded state before the Pacific day ends.
- `backfill_labels.py` and `backfill_iem.py` derive `--recent-days` from the
  current UTC date, not the host-local date, and label coverage requires
  routine temperatures within one hour of both local-day edges.

## [0.1.1] - 2026-11-11

Packaging fix that supersedes 0.1.0, whose source tree omitted the
`polyweather.data` package. Use 0.1.1 or later for new installs.

### Fixed

- Ship the `polyweather.data` package (`gamma`, `clob`, `metar`, `wss`,
  `iem`, `nws_cli`, `forecasts`, `previous`) in the repository and source
  distributions. The runtime `/data/` ignore is now anchored to the repository
  root so it no longer masks package source.
- Pin Ruff's first-party package list so lint results do not depend on the
  interpreter or checkout layout.

## [0.1.0] - 2026-11-11

First public research release: point-in-time data collection, settlement-aware
METAR parsing, forecast and nowcast models, and paper/shadow trading. It does
not place live orders.

### Added

- Point-in-time Postgres schema and migrations for events, markets, books,
  quotes, trades, METAR, daily labels, forecasts, prices and predictions.
- Public-data collectors for Gamma, CLOB REST/WebSocket, Aviation Weather METAR,
  IEM archives, official NWS CLI products and Open-Meteo ensembles.
- Settlement-aware METAR parser, bracket normalization, station registry and
  catalog validation.
- Empirical residual baseline, GFS/ECMWF/ICON equal-weight ensemble, intraday
  METAR nowcast, isotonic calibration and persisted prediction artifacts.
- Walk-forward evaluation, closed-market benchmarks, calibration diagnostics and
  forward-lock audit/scoring workflow.
- Paper fills, shadow settlement, risk/preflight checks and a NautilusTrader
  L1/L2 replay/backtest harness.
- Systemd deployment units, collector loop, health checks, webhook alerts and
  operational runbooks.
- Research, architecture, model card, roadmap and station documentation.

### Notes

- This is a research and paper/shadow-trading release. It does not place live
  orders or require venue credentials.
- The pre-registered forward test starts on 2026-11-10; its manifest is
  `docs/forward-lock.json`.

[Unreleased]: https://github.com/Rodvask/PolyWeather/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/Rodvask/PolyWeather/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Rodvask/PolyWeather/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Rodvask/PolyWeather/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Rodvask/PolyWeather/releases/tag/v0.2.0
[0.1.1]: https://github.com/Rodvask/PolyWeather/releases/tag/v0.1.1
[0.1.0]: https://github.com/Rodvask/PolyWeather/releases/tag/v0.1.0
