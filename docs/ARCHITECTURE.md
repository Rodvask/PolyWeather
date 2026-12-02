# Architecture — PolyWeather

> Contracts and design. The snippets are pseudocode/contracts, not final implementation.

## 1. Principles

1. **Point-in-time by design.** Every feature and prediction carries `as_of` and `source_timestamp`; the builder rejects future data.
2. **A single `SettlementSpec`.** Backtest and production use the same parser and the same bracket definition.
3. **Model/execution separation.** The model runs in a service; the execution layer consumes a prediction contract.
4. **Thin strategy.** The strategy does not train, does not parse rules, and does not download data; it consumes predictions and books.
5. **Reproducibility.** Model version, rule hash, data snapshot, and parser version in every prediction/trade.
6. **Safe degradation.** If a critical datum is missing, size is reduced or trading is paused; it is never "filled in" with a silent assumption.
7. **Minimal complexity.** Docker Compose, Postgres, Redis, Parquet. No Kubernetes in v1.

## 2. Context

```mermaid
flowchart TB
  subgraph External
    PM[Polymarket Gamma/CLOB/WSS]
    AW[Aviation Weather METAR]
    IEM[IEM ASOS]
    OM[Open-Meteo / NBM / HRRR]
    HKO[HKO / NWS CLI]
  end

  subgraph PolyWeather
    COL[Collector]
    DB[(Postgres/Timescale)]
    LAKE[(Parquet)]
    REDIS[(Redis)]
    MODEL[Model service]
    TRADER[Paper execution]
    EVAL[Evaluator]
    OBS[Prometheus/Grafana]
  end

  PM --> COL
  AW --> COL
  IEM --> COL
  OM --> COL
  HKO --> COL
  COL --> DB
  COL --> LAKE
  COL --> REDIS
  DB --> MODEL
  LAKE --> MODEL
  REDIS --> MODEL
  MODEL --> REDIS
  REDIS --> TRADER
  PM <--> TRADER
  TRADER --> DB
  DB --> EVAL
  REDIS --> EVAL
  EVAL --> DB
  DB --> OBS
  TRADER --> OBS
  MODEL --> OBS
```

## 3. Components

| Service | Responsibility | State |
|---|---|---|
| `collector` | Discover events, backfill, WSS of books/trades, METAR, forecasts, CLI/HKO | Stateless + checkpoint in DB/Redis |
| `model` | Features, inference, calibration, blend, publication of predictions | Stateless; artifacts in registry |
| `trader` | Strategy, risk manager, paper execution | Stateful (positions in DB) |
| `evaluator` | Labels, metrics, drift, champion/challenger | Batch |
| `ops` | Prometheus, Grafana, alerts | Stateless |
| `postgres` | Relational data + time series | Stateful |
| `redis` | Streams, cache, locks, pub/sub | Stateful (AOF) |
| `parquet` | Lake for research/backtest | Object storage/local |

**Why not a single process:** the collector and the model can be restarted without touching the trader; the trader must not be blocked by a backfill. Communication is through DB/Redis, not through synchronous calls on the critical path.

### 3.1 Discovery and guard

The collector cannot trust a single page or the tag:

1. It pages `/events?tag_slug=weather&version=v1` and `version=v2` until a page comes back incomplete (Gamma limits to 100 per page). V2 slug lookups also require the `version=v2` filter.
2. For target cities/dates, it tries canonical v1 slugs `{highest,lowest}-temperature-in-{city}-on-{month}-{day}-{year}` and v2 slugs `polyv2-{...}` with `/events?slug=...&version=...`. The tag may omit valid events.
3. It deduplicates by `event_id`/`slug`, validates the prefix, and parses each bracket.
4. It accepts `version in {"v1","v2"}` and selects `clobTokenIds` for v1 or `positionIds` for v2. Missing/unknown versions are marked `unsupported`; no fallback to the other ID family is attempted.
5. It builds an `EventCatalog` with `SettlementSpec` (including `statistic` highest/lowest, `fallback_sources`) and validates the ladder: one lower tail, one upper tail, contiguous intervals, correct width, and consistent units.
6. It rejects the event if there are gaps/overlaps, an unknown station, or a mixed unit.
7. When both protocols list the same station/date/statistic, `select_preferred_catalogs` keeps one ladder. V1 remains the fallback until V2 has open two-sided Gamma books on at least 25% of its markets (minimum two); then the protocol with more two-sided markets wins, with `liquidityNum` as the tiebreak. A V2-only ladder is always accepted. `predict_brackets`, `benchmark_closed` and the settlement audit use this selector so migration overlap cannot duplicate brackets or runs.

This protects against three observed failures: an incomplete first page, an incomplete tag, and a lowest settlement computed as a maximum.

## 4. Data flow

### 4.1 Market lifecycle

```mermaid
stateDiagram-v2
  [*] --> Discovered: Gamma
  Discovered --> Normalized: SettlementSpec + brackets
  Normalized --> Active: books + forecast
  Active --> Active: METAR / forecast / quotes
  Active --> Cutoff: end of local day - margin
  Cutoff --> PendingSettlement: next routine METAR
  PendingSettlement --> Resolved: official outcome
  Resolved --> Reconciled: P&L + redemption
  Reconciled --> [*]
```

### 4.2 Intraday sequence

```mermaid
sequenceDiagram
  participant W as WSS CLOB
  participant C as Collector
  participant D as DB/Redis
  participant M as Model
  participant S as Strategy
  participant X as CLOB
  participant E as Evaluator

  W->>C: book/price_change
  C->>D: quote + snapshot
  C->>D: new METAR
  M->>D: point-in-time features
  M->>M: nowcast + calibration + blend
  M->>D: Prediction
  S->>D: reads Prediction + book
  S->>S: net edge, LCB, size
  S->>X: LIMIT (maker/taker)
  X-->>S: order/trade
  S->>D: order/fill/position
  E->>D: markout, P&L
```

## 5. Repository structure

```
PolyWeather/
├── pyproject.toml
├── uv.lock
├── README.md
├── docs/
│   ├── PLAN.md
│   ├── RESEARCH.md
│   ├── ARCHITECTURE.md
│   ├── ROADMAP.md
│   └── STATIONS.md
├── src/polyweather/
│   ├── config/
│   │   ├── settings.py
│   │   └── venues.py
│   ├── domain/
│   │   ├── settlement.py      # SettlementSpec, parser, rounding, max/min
│   │   ├── stations.py        # registry, slug_city, timezones
│   │   ├── brackets.py        # intervals, normalization
│   │   ├── slugs.py           # canonical event slug build/parse
│   │   ├── catalog.py         # event -> station/spec/ladder validation
│   │   ├── labels.py          # daily settlement labels from METAR
│   │   ├── instruments.py     # venue market metadata -> domain
│   │   └── money.py
│   ├── data/
│   │   ├── gamma.py
│   │   ├── clob.py
│   │   ├── wss.py
│   │   ├── metar.py
│   │   ├── iem.py
│   │   ├── previous.py
│   │   ├── forecasts.py
│   │   ├── cli.py
│   │   └── hko.py
│   ├── storage/
│   │   ├── __init__.py
│   │   └── postgres.py
│   ├── features/
│   │   ├── build.py
│   │   ├── nowcast.py
│   │   └── regime.py
│   ├── models/
│   │   ├── baseline.py
│   │   ├── student_t.py
│   │   ├── nowcast.py
│   │   ├── ensemble.py
│   │   ├── evaluation.py
│   │   ├── emos.py
│   │   ├── quantile.py
│   │   ├── calibrate.py
│   │   ├── blend.py
│   │   └── registry.py
│   ├── research/
│   │   ├── backtest.py
│   │   ├── fill_model.py
│   │   ├── fee_model.py
│   │   └── metrics.py
│   ├── strategy/
│   │   ├── weather_strategy.py
│   │   ├── edge.py
│   │   └── sizing.py
│   ├── risk/
│   │   ├── limits.py
│   │   ├── kelly.py
│   │   └── kill_switch.py
│   ├── execution/
│   │   ├── orders.py
│   │   └── reconcile.py
│   ├── services/
│   │   ├── collector.py
│   │   ├── model_service.py
│   │   ├── trader.py
│   │   └── evaluator.py
│   └── ops/
│       ├── metrics.py
│       └── alerts.py
├── tests/
│   ├── unit/
│   ├── golden/
│   ├── integration/
│   └── replay/
├── scripts/
│   ├── collect.py
│   ├── collect_metar.py
│   ├── collect_forecasts.py
│   ├── collect_previous.py
│   ├── backfill_iem.py
│   ├── backfill_labels.py
│   ├── backfill_previous.py
│   ├── build_persistence_baseline.py
│   ├── backfill_prices.py
│   ├── train_baseline.py
│   ├── walk_forward.py
│   ├── predict_brackets.py
│   ├── evaluate_predictions.py
│   ├── backfill.py
│   ├── promote_model.py
│   ├── smoke_polymarket.py
│   ├── smoke_settlement.py
│   ├── sweep_settlements.py
│   ├── market_metadata.py
│   ├── spread_report.py
│   └── volume_report.py
├── migrations/
│   ├── 0001_core.sql
│   ├── 0002_event_metadata_hash.sql
│   ├── 0003_price_history.sql
│   ├── 0004_forecasts.sql
│   ├── 0005_forecast_content_hash.sql
│   ├── 0006_settlement_labels.sql
│   ├── 0007_previous_daily_forecasts.sql
│   ├── 0008_predictions.sql
│   ├── 0009_prediction_quote_timestamp.sql
│   ├── 0010_model_registry.sql
│   ├── 0011_book_quote_timestamp_check.sql
│   └── 0012_shadow_decisions.sql
├── docker/
│   └── compose.yaml
└── notebooks/
```

## 6. Data model

### 6.1 Main tables

| Table | Key fields | Notes |
|---|---|---|
| `stations` | `station_id`, `icao`, `name`, `timezone`, `country`, `unit`, `venue` | Versioned registry |
| `events` | `event_id`, `slug`, `title`, `neg_risk`, `rule_hash`, `start`, `end` | Gamma |
| `markets` | `market_id`, `event_id`, `condition_id`, `question`, `bucket_low`, `bucket_high`, `bucket_label`, `token_yes`, `token_no`, `tick_size`, `min_size`, `status` | Unique per event/bucket |
| `settlement_specs` | `venue`, `market_id`, `source`, `station_id`, `date_local`, `timezone`, `statistic`, `unit`, `bracket_width`, `fallback_sources`, `parser_version`, `rule_hash` | Immutable per version |
| `metar_reports` | `station_icao`, `observed_at_utc`, `raw`, `report_type`, `temp_c`, `dewpoint_c`, `is_correction`, `source`, `revision`, `received_at` | Timescale |
| `forecast_runs` | `run_id`, `station_id`, `model`, `run_time`, `fetched_at`, `source`, `content_hash` | Vintage of a download; `run_time` may be NULL |
| `forecast_values` | `run_id`, `variable`, `member`, `valid_time`, `value`, `unit` | Hourly members; PK `(run_id, variable, member, valid_time)` |
| `settlement_labels` | `station_id`, `date_local`, `statistic`, `source`, `input_source`, `value`, `unit`, `bracket`, `parser_version` | Immutable daily label per parser/source version |
| `previous_daily_forecasts` | `station_id`, `model`, `lead_days`, `date_local`, `statistic`, `value`, `unit`, `hour_count`, `fetched_at` | Historical deterministic forecast reduced to local daily maximum/minimum |
| `quote_ticks` | `token_id`, `instrument_id`, `market_id`, `bid_price`, `ask_price`, `bid_size`, `ask_size`, `observed_at`, `received_at` | Forward WSS; append-only dedupe; 8-day raw retention |
| `trade_ticks` | `token_id`, `instrument_id`, `market_id`, `price`, `size`, `aggressor_side`, `exchange_trade_id`, `observed_at`, `received_at` | Forward WSS only; Data API history is separate; 8-day raw retention |
| `data_api_trades` | `row_hash`, `condition_id`, `token_id`, `proxy_wallet`, `side`, `price`, `size`, `observed_at`, `transaction_hash`, `outcome_index`, `raw` | Historical Data API v2 taker trades; wallet-side, block-second timestamps |
| `data_api_activity` | `row_hash`, `proxy_wallet`, `condition_id`, `token_id`, `activity_type`, `side`, `price`, `size`, `usdc_size`, `observed_at`, `transaction_hash`, `outcome_index`, `raw` | Historical Data API v2 activity (trades, redeems, splits, …) |
| `order_book_snapshots` | `market_id`, `ts`, `side`, `price`, `size`, `level` | Timescale; forward |
| `predictions` | `prediction_id`, `market_id`, `as_of`, `model_version`, `p_raw`, `p_cal`, `p_final`, `p_lcb`, `dist_json`, `features_hash` | Immutable |
| `model_versions` | `model_version`, `model_family`, `created_at`, `data_cutoff`, `config_hash`, `config`, `artifact_path`, `artifact_sha256`, `status` | Immutable registry of JSON artifacts; `status` research by default |
| `model_evaluations` | `model_version`, `window_start`, `window_end`, `n_ladders`, `n_brackets`, `brier`, `logloss`, `top1`, `n_decisions`, `n_orders`, `n_filled`, `n_settled`, `notional`, `fees`, `net_pnl`, `wins`, `roi`, `fill_rate`, `avg_slippage`, `is_best`, `promote`, `current_champion`, `reason`, `evaluated_at` | Append-only snapshot of forward evaluation and counterfactual economics |
| `orders` | `order_id`, `client_order_id`, `market_id`, `side`, `type`, `price`, `qty`, `status`, `created_at` | Audit |
| `fills` | `fill_id`, `order_id`, `ts`, `price`, `qty`, `fee`, `rebate` | P&L |
| `positions` | `market_id`, `qty`, `avg_price`, `realized_pnl`, `settled` | Reconciliation |
| `evaluations` | `model_version`, `window`, `brier`, `log_loss`, `crps`, `ece`, `pnl`, `dd` | Evaluator |
| `data_health` | `source`, `last_ts`, `lag_s`, `status` | Alerts |

### 6.1.1 Implemented v0 schema

Migration `migrations/0001_core.sql` is applied on Postgres 16 and creates:

- `schema_migrations`: tracking of applied migrations.
- `event_snapshots`: append-only Gamma catalog. Logical key `(event_id, metadata_hash)`; `observed_at` marks the first time that stable projection was seen.
- `market_snapshots`: brackets and metadata tied to an `event_snapshot_id`; `UNIQUE (event_snapshot_id, market_id)`. Migration `0031` adds `metadata_hash`, the hash of the stable market projection (the market part of `catalog_metadata`). `record_market` compares it with the newest row of the same market and reuses that row when nothing changed, so a new event vintage only writes the markets whose projection actually changed; readers that pick the newest row per market (`latest_book`, capacity/liquidity/execution reports, shadow fills) are unaffected. `raw` therefore holds the payload of the vintage that last changed the stable projection: volatile fields are already excluded from the vintage hash, and prices live in `book_snapshots`/`price_history`.
- `book_snapshots`: raw CLOB book (bids/asks), best bid/ask, sizes, and `observed_at`; `UNIQUE (market_id, token_id, observed_at)`. REST `/book` polling archive, pruned to 30 days (see the retention table).
- `quote_ticks` / `trade_ticks` (migration 0013): top-of-book and forward trades from the direct Polymarket market WebSocket (`scripts/collect_wss.py`). `quote_ticks` deduplicates by `(token_id, observed_at, bid_price, ask_price, bid_size, ask_size)`; `trade_ticks` by `(token_id, observed_at, price, size, aggressor_side)`. `observed_at` is the venue event timestamp and `received_at` is the local reception time. Raw top-of-book ticks are retained for **8 days** by `received_at` (`scripts/prune_quote_ticks.py`); older rows are discarded because no Parquet/Redis archive exists yet. Predictions, labels, `price_history` and aggregates are separate and preserved (`book_snapshots` has its own 30-day window, see 6.2); `price_history` plus labels remain the long-term market record. `received_at-observed_at` **is not pure latency**: the collector re-emits its last known state for a token that did not change, so an old event timestamp is not a delayed write; that is why the archive uses both timestamps and the execution filter is applied downstream. There may be multiple rows with the same `(token_id, observed_at)` and different size/state; do not deduplicate by timestamp alone. Full WSS L2 books live in `wss_book_updates` as periodic snapshots; `book_snapshots` keeps the REST `/book` polling path.
- `price_history`: CLOB points (`token_id`, `market_id`, `observed_at`, `price`, `fidelity_min`, `source`); PK `(token_id, observed_at)`. The backfill uses `startTs`/`endTs` with `fidelity` and without `interval` to avoid `max` downsampling.
- `data_api_trades` / `data_api_activity` (migration 0021): historical Data API v2 feeds. `row_hash` is a SHA-256 over identity fields only (`condition`, token, wallet, side, price, size, timestamp, transaction hash, outcome index for trades; plus activity type and USDC size for activity), so profile/title enrichment does not create a new row. `ON CONFLICT (row_hash) DO NOTHING` makes backfills idempotent. `observed_at` is the API's block timestamp with one-second resolution; `raw` preserves the full upstream row. The trade `side` is the wallet's side, not the WSS aggressor side, hence the separate tables. The feed exposes no per-fill id, so two rows with the same identity projection (including transaction hash, token, wallet, side, price, size and timestamp) collapse into one; this is the idempotency tradeoff.
- `metar_reports`: METAR/SPECI from aviationweather with `observed_at_utc`, `report_type`, `raw`, temperature, dew point, and `is_correction`; append-only revision by report hash.
- `forecast_runs`: one ensemble download per station/model with `run_time` (NULL if the source does not expose it), `fetched_at` (reception time), returned coordinates, `source`, `raw` JSON, and `content_hash`. `UNIQUE (station_id, model, content_hash)` deduplicates the same content even if `generationtime_ms` changes or the download is repeated; the first `fetched_at` is kept.
- `forecast_values`: hourly values per `variable`, `member` (`control`, `member01`…) and `valid_time`; up to 31 GFS members and 51 ECMWF members per run.
- `settlement_labels`: daily outcome per station/statistic (`highest`/`lowest`) computed from archived METAR or NWS CLI; stores value, unit, bracket, report counts, and `parser_version`. It is deduplicated by `(station_id, date_local, statistic, source, input_source, parser_version)`. For CLI, `input_source` includes the `product_id` (`nws_api:<uuid>`), so an official correction creates a new row that wins by `label_id` instead of colliding with the initial report.
- `previous_daily_forecasts`: deterministic Open-Meteo Previous Runs forecast (`gfs_seamless`, `ecmwf_ifs025`, `icon_seamless`) aggregated to the local day's maximum/minimum for each lead 1–7; `ncep_nbm_conus` is also ingested: 7,630 lead1 history rows at the five US stations from 2024-10-08, and `collect_previous.py` adds leads 1–7 forward (250 rows as of 2026-11-11). The derived `persistence` model adds 10,440 previous-day rows (`source='derived_persistence'`, 2024-01-02→2026-11-10). `hour_count` allows detecting partial days; PK `(station_id, model, lead_days, date_local, statistic)`. It is the historical base of the residual baseline.
- `prediction_runs` / `bracket_predictions` (migrations 0008/0009/0011): immutable run with `as_of`, `data_cutoff`, `target_date`, `model`, `model_version`, `lead_days`, `config_hash`, and `config` JSON; rows per bracket with probability, `probability_lcb`, `probability_ucb` (migration 0020), price and source (`book`/`book_stale`/`gamma`), `market_price_observed_at` (book timestamp; NULL for Gamma because that source does not expose a timestamp), `edge`, `edge_lcb`, and `features_hash`. Migration 0011 requires a timestamp when the source is `book` or `book_stale`; it remains `NOT VALID` because of 8 legacy rows without a timestamp, so it protects new rows without rewriting history. The run is deduplicated by its audit keys and the rows by `(run_id, station_id, statistic, market_id, bracket_label)`. This is the research v0 schema; the production `predictions` table remains the goal.
- `model_versions` (migration 0010): immutable registry per `model_version`; stores `model_family`, `data_cutoff`, `config_hash`, `config`, `artifact_path`, `artifact_sha256`, and `status`. Reusing a version with another hash fails. The artifact is canonical JSON with residual groups and does not depend on joblib.
- `shadow_decisions` (migration 0012): paper fills tied to a run and to a `bracket_predictions` row, with `config_hash`/`config`, observed book, fill, fee, `net_edge`, and decision (`BUY`/`NO_EDGE`/`DUPLICATE_EVENT`). The key `(run_id, prediction_id, config_hash)` makes reruns idempotent. Migration `0032` adds `side` (`YES`/`NO`, default `YES` for every older row): `yes_token` still identifies the YES leg, while `probability`/`probability_lcb`, `best_ask` and the fill columns describe the traded side, so a NO row stores `1 - p`, `1 - p_ucb` and the mirrored ask. `outcome`/`settled_at`/`pnl` are filled in later and always mean "the traded side won": a YES buy wins when its bracket settles, a NO buy when it does not. P&L only for `BUY`; the rest remain as counterfactual without a position. There are no real orders or fills.
- `data_health`: freshness (`last_ts`, `lag_s`, `status`) written by the Gamma, CLOB, WSS, prices, METAR, forecasts, and NWS CLI collectors; for archives/backfills, `lag_s` may be NULL and does not represent live freshness. Historical Data API backfills do not write `data_health` at all: they are not live sources, and a zero-row backfill must not leave an unknown-source warning.
- `scripts/data_quality_report.py`: audits the historical event corpus for catalog errors, token price coverage/fidelity, event-snapshot revisions, settlement-label coverage, station-local `endDate` alignment and DST days. 2025: 5,970 tokens all with 15-min price rows; **0 invalid catalogs** after unit/dash normalization. Cross-unit London °F ladders remain market-native (spec unit F, modal 2°F width); labels without an explicit unit inherit the ladder unit, and labels in the other unit are converted before settlement/evaluation. The 21 `endDate` close-time boundaries outside the station-local target day are informational; target dates align with the slug.
- `scripts/ops_dashboard.py`: read-only static dashboard (`artifacts/dashboard/latest.html` + `.json`) built only from Postgres. It joins `data_health` real age (`now - last_ts`), core table counts, latest quote/book/label/prediction/forecast timestamps, and the same gap primitives as `data_gap_report.py` (`src/polyweather/ops/gaps.py`) for quote events, quote receipts, book events and REST inserts. It has no server, JavaScript or external assets; `polyweather-dashboard.timer` refreshes it every 15 min.
- `src/polyweather/admin/`: FastAPI + React read-only operations console. The API is versioned under `/api/v1`, authenticated with a signed HttpOnly cookie (or `ADMIN_API_TOKEN` for scripts), and backed by `AdminStore`, which only issues `SELECT`s. The Vite build in `web/admin/dist` is served by FastAPI; there is no Node process at runtime. See `docs/ADMIN_STACK.md`.
- `scripts/markout_report.py`: read-only post-fill markouts for persisted **YES-side** shadow BUYs (NO rows are filtered out: their markout belongs to the NO token's book, which the collector does not store). It accepts `--horizons 1,5,60` and `--max-quote-gap-seconds` (default 300), uses the latest quote after entry that is no more than `gap` seconds before `entry+horizon`, and reports gross mid, net executable bid after the recorded `fee_per_share` (entry fee only; exit fee not modeled), return bps, win rate and quote lag. `src/polyweather/ops/markouts.py` owns the pure aggregation; `make markouts` wraps the script. Missing quotes are counted per horizon, never imputed.
- `scripts/data_gap_report.py`: reports three distinct signals: gaps between unique `observed_at` values (market activity), gaps between global `received_at` values (collector continuity; a re-emitted snapshot with an old timestamp does not hide a reception stall), and event age `received_at - observed_at` (not pure latency: it includes snapshots with an old timestamp/unchanged tokens). It also counts rows with the same `(token_id, observed_at)` (`same_timestamp_rows`), discounts warmup, and separates invalid rows from rows without depth/one-sided. Book gaps are reported as `insert_gap` (`insert_gap_kind=rest_polling_5min`) and reflect the 5-min REST/insertion cycle, not WSS liveness; quote gaps are `receipt_gap` (`receipt_gap_kind=wss_stream`). The report cuts by `received_at <= end` (quotes) and `created_at <= end` (books), so a fixed window does not absorb later late writes. `scripts/capacity_report.py` (`make capacity`) measures L2 ask capacity and per-token book continuity on two-sided YES books. Capacity is visible ask depth at `min(--max-price, mid + --max-impact-ticks * tick)`; the default two-tick impact ceiling matches the strategy gate, so a wide spread yields zero capacity rather than counting the whole ladder. It reports p50/p90/p95/max capacity, top depth, level count, threshold counts (5/10/25/50/100 shares), and per-token `rest_book_gaps` p50/p95/p99/max. Stored books come from the 5-minute REST poll, so the gap numbers measure archive continuity, not WSS liveness. Read-only.

`metadata_hash` is computed over a stable projection of the event: identity, rules, tokens, tick/min size, state, fees, and dates, with markets sorted by `id`. Volatile Gamma fields (`liquidity`, `volume`, `bestBid/Ask`, `lastTradePrice`, `outcomePrices`, `spread`, `competitive`, `updatedAt`, etc.) do not create a new vintage; the full `raw` is preserved in `event_snapshots.raw` and prices are captured separately in `book_snapshots`. Migration `0002_event_metadata_hash.sql` renamed `raw_hash` to `metadata_hash`. Timescale is not enabled yet: the tables are regular Postgres; conversion to hypertables will happen when the image/extension is added to the compose. Redis, Parquet, and the `market_quotes` and `trades` derivatives are still pending. `quote_ticks`/`trade_ticks` already cover the WSS forward data and `book_snapshots` preserves the REST L2.

### 6.2 Indexes/partitions

- Timescale hypertables by `observed_at` in `metar_reports`, `forecast_values`, `quote_ticks`, `trade_ticks`, `book_snapshots` (pending; v0 uses regular Postgres).
- Indexes by `(market_id, ts)` and `(station_id, ts)`.
- The separate descending `(token_id, observed_at DESC)` indexes on `quote_ticks` and `wss_book_updates` were dropped (migration `0029`): the unique token/time keys already cover token-scoped ordered scans, and the duplicates consumed ~9 GB with negligible usage.
- Monthly partitions are planned but not implemented. Retention is defined once in `src/polyweather/storage/retention.py` (window, floor, age clock, guard, batch size, reason) and each `scripts/prune_*.py` is a thin wrapper; the same numbers are deployed in `polyweather-prune.service`/`polyweather-prune.timer` and `docker/crontab`, every 6 hours. The systemd unit runs all five pruners as one oneshot job with `TimeoutStartSec=4h`, so a first-run backlog of every table is not killed mid-prune (the Docker crontab has no equivalent timeout; each job is a separate process).

| Table | Window | Age clock | Guard kept regardless of age | Why |
|---|---|---|---|---|
| `wss_book_updates` | 30 h | `received_at` | — | covers the 24 h G1 window with a 6 h margin; the collector stores one full-book snapshot per token per interval instead of one row per L2 delta, so the table grows with the token count, not with book churn |
| `quote_ticks` | 8 days | `received_at` | — | keeps the 7-day markout report complete (including its oldest day); per-token conflation to one row per `--quote-seconds` bounds the rate and the table reuses pruned space |
| `trade_ticks` | 8 days | `received_at` | — | the only reader (`scripts/execution_style_report.py`) pairs trades with `quote_ticks` in the same window, so a longer trade window would not be readable by anything |
| `book_snapshots` | 30 days | `observed_at` | the newest row per token, the row a `shadow_decisions.book_observed_at` or `bracket_predictions.market_price_observed_at` references | covers the liquidity/capacity/execution/forward report range, the 8-day markout window and the current forward epoch; fills, reconcile and markouts re-read the exact book, and `latest_book` without `as_of` needs the newest row of a token whose data stopped |
| `market_snapshots` | 30 days | `created_at` | the newest row per market, every market referenced by a `bracket_predictions` or `shadow_decisions` row | matches the book window so catalog joins stay possible; a referenced market keeps all of its vintages, because replaying a prediction or paper fill re-reads the catalog as of its own timestamp |
| `event_snapshots` | 30 days | `created_at` | the newest row per event, every event that still has market rows, every event referenced by a prediction or paper/shadow row | `latest_events`/gate G1 need the current vintage; market rows are pruned first, so a vintage is only removed when nothing hangs from it |

`data_api_trades`/`data_api_activity` have no window: the documented corpus starts in January 2025, so a rolling window would delete its oldest months and fight the per-condition backfills, and only the unscheduled `scripts/backfill_data_api.py` writes them. `scripts/prune_data_api.py` remains only as a guard that refuses and exits 2 without connecting.

Retention is always a delete of the oldest rows, never a rewrite, and every window is also a floor: a shorter value is rejected instead of quietly dropping data a reader needs (the spec windows floor at their documented value — `book_snapshots` at 30 days, not a narrower report minimum; the legacy `wss_book_updates` pruner floors at its 24 h G1 window under the 30 h default). Rows written before migration `0031` have `market_snapshots.metadata_hash = NULL` and are compared as changed once; the next write fills the column. Retention windows that use `created_at` measure reception age, so a historical catalog backfill keeps its full window instead of being pruned on arrival. Every pruner runs inside a session-level `pg_try_advisory_lock` keyed by the table name (`prune_lock`), so an overlapping cron and systemd run prints `skipped <table>: advisory lock held by another retention run` and exits 0 instead of deleting the same rows twice or racing; an applied run records one `prune_<table>` row in `data_health`, and a shared `prune_health_source()`/`skipped_result()` keep both formats identical across the spec-driven and the legacy pruners. Permanent by design: `price_history`, `metar_reports`, `forecast_runs`/`forecast_values`, `previous_daily_forecasts`, `settlement_labels`, `prediction_runs`/`bracket_predictions`, `shadow_decisions`, `model_versions`/`model_evaluations`, `drift_reports`/`drift_scopes`, `data_api_trades`/`data_api_activity` (the Data API research corpus from January 2025) and `data_health` are the point-in-time research record and are never pruned by these scripts. Raw rows are not a self-contained book: a replay must require a WSS snapshot and fail closed without one. REST snapshots are not used as an anchor because they are a separate polling path, not because price-level deltas would be inapplicable; the WSS snapshot is authoritative. Aggregates are permanent once built.
- `predictions` partitioned by month; never updated, only inserted.

### 6.3 Parquet

- `lake/market_quotes/venue=polymarket/year=/month=/...`
- `lake/order_book/...`
- `lake/metar/...`
- `lake/forecasts/model=/run_date=/...`
- `lake/labels/...`
- Partitioned by date for research; compact small files.

## 7. Data contracts

### 7.1 Domain

```python
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum


class Venue(str, Enum):
    POLYMARKET_GLOBAL = "polymarket_global"
    POLYMARKET_US = "polymarket_us"


class SettlementSource(str, Enum):
    METAR_ROUTINE = "metar_routine"
    NWS_CLI = "nws_cli"
    HKO = "hko"
    WEATHER_UNDERGROUND = "weather_underground"


class SettlementStatistic(str, Enum):
    HIGHEST = "highest"
    LOWEST = "lowest"


class Unit(str, Enum):
    C = "C"
    F = "F"


@dataclass(frozen=True)
class SettlementSpec:
    venue: Venue
    market_id: str
    station_id: str
    date_local: date
    timezone: str
    source: SettlementSource
    statistic: SettlementStatistic
    unit: Unit
    bracket_width: Decimal
    fallback_sources: tuple[SettlementSource, ...]
    parser_version: str
    rule_hash: str


@dataclass(frozen=True)
class SettlementResult:
    market_id: str
    value: Decimal
    unit: Unit
    bracket: str
    report_count: int
    routine_report_count: int
    parser_version: str
    is_final: bool
```

- `fallback_sources` is metadata for the orchestrator; `settlement_value` does not implement the Weather Underground/lowest-bracket fallback. If there are no routine reports with temperature, it raises `ValueError`; the fallback is resolved in the data/operations layer and remains audited.
- `is_final` is an audit claim by the caller: the default computation returns `False` until the settlement is confirmed; do not infer finality just because the parser produced a value.

### 7.2 Observations and forecasts

```python
@dataclass(frozen=True)
class MetarObservation:
    raw: str
    station_icao: str | None
    report_type: str  # "routine" | "speci"; COR flag separate
    observed_at_utc: datetime | None
    temp_c: Decimal | None
    dewpoint_c: Decimal | None
    is_correction: bool
    source: str
    revision: int


@dataclass(frozen=True)
class ForecastRun:
    station_id: str
    model: str  # "gfs_seamless", "ecmwf_ifs025"
    run_time: datetime | None  # NULL when the source does not expose it
    fetched_at: datetime  # conservative first-observation vintage
    source: str
    values: tuple[ForecastValue, ...]  # variable, member, valid_time, value, unit


@dataclass(frozen=True)
class ForecastValue:
    variable: str  # "temperature_2m"
    member: str  # "control", "member01"…
    valid_time: datetime
    value: Decimal  # source-native unit (°C)
    unit: str


@dataclass(frozen=True)
class SettlementLabel:
    station_id: str
    date_local: date
    statistic: SettlementStatistic
    source: SettlementSource
    input_source: str  # "iem_asos"
    value: Decimal
    unit: Unit
    bracket: str
    report_count: int
    routine_report_count: int
    parser_version: str
```

### 7.3 Prediction

```python
@dataclass(frozen=True)
class Prediction:
    prediction_id: str
    market_id: str
    as_of: datetime
    model_version: str
    p_raw: float
    p_cal: float
    p_final: float
    p_lcb: float
    distribution: dict  # params + quantiles
    features_hash: str
    data_cutoff: datetime
```

Rules:

- `p_final` and `p_lcb` in `[0,1]`; `p_lcb <= p_final`.
- `p_final` of the normalized ladder; if the ladder is incomplete, `p_final` is computed with the model and marked `coverage`.
- `as_of >= data_cutoff`; there are no later features.
- `prediction_id` is a ULID/UUIDv7 for temporal ordering.

### 7.4 Order/risk

Implemented in `src/polyweather/execution/`:

```python
@dataclass(frozen=True)
class OrderIntent:
    client_order_id: str  # deterministic: prediction + token + config_hash
    market_id: str
    token_id: str
    side: Literal["BUY", "SELL"]
    order_type: Literal["LIMIT"]
    time_in_force: Literal["IOC", "GTC"]
    limit_price: float
    quantity: float
    created_at: datetime
    post_only: bool = False


@dataclass(frozen=True)
class OrderPlan:
    prediction_id: int
    event_id: str | None
    target_date: date
    station_id: str
    statistic: str
    market_id: str
    token_id: str
    bracket_label: str
    probability_lcb: float
    config_hash: str
    min_order_size: float
    intent: OrderIntent
    expected_edge: float
    expected_fill: PaperFill
```

`plan_buy_order()` is the only path that converts a prediction into an order: it caps the price at `min(0.999, p_lcb)`, rounds it down to the venue tick, requires visible depth ≥ `max(min_order_size, venue_min_order_size)`, computes `expected_edge`, and emits a candidate LIMIT IOC `OrderIntent` with quantity rounded to 2 decimals. `execute_paper()` consumes the same `OrderIntent` against the L2 ladder. `OrderPolicy` carries sizing, fee, and thresholds. The scripts receive tick and minimum from the venue book; if `latest_book` cannot resolve metadata from `market_snapshots`, they **skip** the row (`missing_metadata`) instead of assuming `0.001`.

`src/polyweather/execution/risk.py` implements the pure gate: `RiskLimits` (absolute amounts per order/event/station/total, maximum open events, edge, minimum size, daily loss, and drawdown), `RiskState` (exposure, open events, `realized_pnl_today`, `drawdown_fraction`, `halted`), and `RiskDecision`. `evaluate_order()` applies the kill switch first (`halted`, `daily_loss_limit`, `drawdown_limit`), then approves, reduces quantity, or rejects; `apply_risk_decision()` updates the state. Reduced quantities receive a new `client_order_id` because quantity is part of the idempotency key. `scripts/preflight_orders.py` is the dry-run consumer: it reads a persisted run, builds plans with the same `plan_buy_order`, applies the gate, and emits the approved intents; `--live-books` uses the public CLOB `/book`, `--shadow-state` loads the paper portfolio, but **does not sign or send orders**. Live execution is still pending.

`src/polyweather/execution/portfolio.py` turns shadow rows into `PaperPortfolio`: unsettled BUYs form exposure per event/station and settled BUYs form realized P&L. Equity is bankroll + realized P&L; open positions are held at cost (no mark-to-market), so their cost cancels between cash and position. Drawdown is peak-to-current over that equity and `realized_pnl_today` uses the UTC date of `settled_at`. The cutoff is point-in-time: with stored books, `prediction_runs.as_of` is used; with `--live-books`, the current time. A position counts as open if its book was observed before the cutoff and there was no settlement before the cutoff; P&L only includes settlements `<= cutoff`. `PostgresStore.shadow_portfolio()` optionally excludes the run being preflighted so its own hypothetical fills are not counted twice, and reconstructs **one decision per event**: a realized decision wins over an open duplicate, then the earliest decision, so repeated cycles or ensemble/nowcast runs cannot add a second YES for the same event. `scripts/shadow_marks.py` is a separate read-only mark-to-market surface: `shadow_portfolio(as_of)` attaches the latest stored quote at or before the cutoff to each open position — the YES best bid for a YES position, and the mirror of the YES best ask (`1 - ask`) for a NO position, the same complement contract used for its entry, not a stored NO book — and `src/polyweather/ops/shadow_marks.py` aggregates fresh marks while counting missing books as unpriced and marks older than `--max-book-age-seconds` as stale. Marks exclude exit fees and slippage and do not change risk sizing or `PaperPortfolio` equity.

`src/polyweather/execution/sizing.py` implements fractional Kelly: `kelly_fraction(p_lcb, c)` returns `max(0, (p-c)/(1-c))`, `SizingPolicy` carries bankroll, `λ`, multiplier, and cap, and `size_order()` uses the unit cost of the expected fill (average price + fee) to convert the wager `B·λ·f*·m_t` into shares. The preflight probes at the maximum allowed, computes the quantity, and **replans** to obtain fill/edge at that size; the gate then applies the absolute caps. Shadow keeps size fixed so that signal measurement does not change with bankroll. Connecting live positions/fills, per-region correlation, and multiplier calibration is still pending.

## 8. Execution, fills and backtest

`nautilus_trader` was removed on 2026-12-01 (task `drop-nautilus-lean-storage`): the market-data path is a direct WebSocket collector and the fill/settlement harness is in-repo. The NautilusTrader-era measurements in `docs/EVIDENCE.md` and `docs/ROADMAP.md` remain as dated history.

### 8.1 Market data

- `scripts/collect_wss.py` connects to `wss://ws-subscriptions-clob.polymarket.com/ws/market` with `websockets`; there is no data-client node. It subscribes the current and next event per city/kind, builds a local L2 book per token from `book`, `price_change` and `last_trade_price` messages, and a background writer batches three streams to Postgres: `quote_ticks` (top of book), `trade_ticks`, and at most one full-book `wss_book_updates` row (`is_snapshot=true`) per token per `--snapshot-seconds` (default 60) and only when the book changed. `quote_ticks` is conflated to at most one row per token per `--quote-seconds` (default 10): a top-of-book change inside the interval stays pending, with `observed_at` set to the venue time of that state, and the first quote of a connection is stored immediately. A ~1 s timer stores the pending quote and snapshot of every token, so a quiet token does not keep its last observed state unpublished, and a clean shutdown forces that flush before the writer closes. A token's book is reset on an invalid venue message (`WssTickError`) and on any failure of a **book-mutating** event (`book`, `price_change`), because such a message may have applied part of its levels and the venue does not resend a book on its own; a failure of any other event (`last_trade_price`, unknown types) only reads the book, so the book is kept and the failure is logged and counted per event type.
- The connection reconnects with backoff and re-runs discovery before resubscribing, so the daily market roll keeps working. While a connection stays open, discovery also re-runs every `--rediscover-minutes` (default 60) and subscribes only the added tokens on the same socket with incremental `subscribe`/`unsubscribe` frames, so a roll no longer depends on a reconnect; `polyweather-wss.service` sets no `RuntimeMaxSec`, so nothing restarts the socket on a timer. `data_health` keeps the `wss` heartbeat and the `wss_book` book source; rows are change-gated, so `wss` is critical after 900 s and `wss_book` is a warning after 900 s without a row.
- `wss_book_updates` is unique on `(token_id, observed_at, sequence)`; `sequence` is derived from the venue timestamp, so a re-sent snapshot is deduplicated by `ON CONFLICT DO NOTHING`. Legacy pre-2026-12 delta rows (`is_snapshot=false`) are still replayed on top of their anchor snapshot.
- For the past without L2: build a synthetic top-of-book quote; the venue book is the only L2 source.

### 8.2 Instruments

- A market is identified by `{condition_id}-{token_id}`; the YES/NO token is not the market.
- The tick is not uniform: `price_increment` is 0.001 in most markets and 0.01 in others, and the real CLOB minimum is **5 shares**, so both are read from the stored market metadata rather than assumed. The observed venue grid was `price_precision=4`, `size_precision=6`, `size_increment=0.000001`.
- **Expiration comes from Gamma `endDate`**: in London lowest 10-Nov it is `2026-11-10T12:00Z`, before the local day ends (23:59Z) and before settlement (~03Z on the 11th). Never use it as a cutoff or as the real contract end.
- The `SettlementSpec` lives in our domain and is associated by `market_id`.
- **Protocol V2:** V2 is identified by Gamma's `positionIds` and a `polyv2-...` slug, never the v2 `clobTokenIds`. Discovery, catalog, WSS/book collection and storage dual-read v1/v2; unknown versions are rejected. V2 books are still empty, so v1 remains the only source of executable liquidity until Polymarket seeds V2. See `docs/RESEARCH.md`.

### 8.3 Fee model

The taker fee is the documented `fee = 0.05 · shares · p · (1-p)` in pUSD, charged per fill level by `src/polyweather/models/economics.py:paper_fill_asks`. The paper path and the fill engine both call that helper, so they cannot drift; at 0/1 settlement the formula is zero, matching redemption. `tests/test_fee_engine.py` pins it: `p=0.5`, `qty=100` → **1.25 pUSD**; `p=0.1`, `qty=100` → 0.45 pUSD. A result of 6.25 for the first case would correspond to a 0.25 rate, not the documented 0.05; do not adjust the model to that value. Gamma returned empty `fees` in the probe and CLOB `maker_base_fee`/`taker_base_fee` (1000 in London) is unconfirmed, so a real fill and reconciliation remain pending.

### 8.4 Backtest

`src/polyweather/execution/fill_engine.py` (`run_entry_backtest`, `run_l2_entry_backtest`, `run_plan_backtest`) is the in-repo matcher: a single BUY IOC, the taker fee above, and a cash ledger. `Quote` and `BookSnapshot` are explicit Decimal inputs with integer nanoseconds; quotes must be uncrossed with positive sizes and prices stay in `[0, 1]`. The order is evaluated only at the first quote or snapshot at or after `entry_ts_ns`, because it is a single point-in-time paper decision rather than a resting order. `run_entry_backtest` matches up to the top-of-book ask size. `run_l2_entry_backtest` treats each snapshot as a complete book reset and walks its ask levels in ascending price order, capped by the limit; the shared `paper_fill_asks` owns the walk and the per-level fee. The `run_plan_backtest` wrapper uses the shared `OrderPlan` limit and quantity without trimming. Passing `settlement_price` (0/1) closes the position at that price and `account_pnl` comes from the cash ledger, including the entry commission.

The CLI keeps the historical `*_nautilus` names: `scripts/backtest_nautilus.py`, `scripts/replay_quotes_nautilus.py` and `scripts/replay_l2_nautilus.py` all run the in-repo engine, and `benchmark_closed.py --nautilus` is an alias of `--fill-engine`. `execution/replay.py` + `scripts/replay_quotes_nautilus.py` build the L1 series from real `quote_ticks` (`quote_window` deduplicates by timestamp and discards rows without price/size, crossings and non-positive sizes); with top-of-book only, the fill is limited to the top size. `PostgresStore.book_window` + `scripts/replay_l2_nautilus.py` feed L2 snapshots from `book_snapshots`. `scripts/reconcile_shadow_l2.py` replays YES-side shadow BUY decisions through the same engine (NO rows are skipped, since their entry walked the mirrored bid ladder rather than the ask side).

Pinned in `tests/test_fill_engine.py` and `tests/test_fee_engine.py`: buy 10 @0.50 → fee 0.125, settlement 1 → +4.875, settlement 0 → −5.125. This is a fill/fee/settlement check and a building block, **not a multi-event historical backtest**: quotes and books are caller input and there is no latency, slippage or maker fill.

The earlier NautilusTrader harness was measured on `2.0.0rc8` and `2.0.0rc9`: settlement through `InstrumentClose(CONTRACT_EXPIRED)`, a 100-share shadow BUY at 100 @ 0.10344 matching the paper fill, and 7/7 reconciled BUYs with a maximum P&L delta of 0.0000330645 pUSD. Those measurements stay in `docs/EVIDENCE.md` and `docs/ROADMAP.md` as dated history; the harness, the Nautilus smokes and `tests/test_nautilus_backtest.py`/`tests/test_nautilus_fee.py` were removed with the dependency. Pending: historical L2, latency/slippage, maker fill, and promotion of the replay to a strategy backtest.

### 8.5 Strategy

There is no strategy node. `src/polyweather/execution/strategy.py:plan_buy_order` converts a prediction into an `OrderPlan`, `src/polyweather/execution/paper.py:execute_paper` or the fill engine consumes it, and the shadow scheduler drives the cycle. It does not download forecasts or parse METAR; it consumes `Prediction` + book + risk.

**NO-side is not a free hedge:** `NO_i` pays 1 unless bracket `i`. Observed two-sided books satisfy `NO ask = 1 - YES bid` and `NO bid = 1 - YES ask`, so top-of-book NO edge is `b_i - p_i - fee` and can be evaluated from existing YES books; duplicate NO capture is only needed if the complement breaks or depth does not mirror. A low model probability alone does not create edge. `YES_k + NO_j` pays 2 if `k`, 0 if `j`, 1 otherwise (long-`k`/short-`j`), and buying NO on every `j != k` plus `YES_k` replicates `2*YES_k + (n-2)` cash. A conservative NO LCB requires `1 - p_upper`, not `1 - p_lcb`; `predict_brackets` now persists `probability_ucb` (migration 0020) and `scripts/no_side_report.py` evaluates `yes_bid - p_ucb - fee` from fresh cutoff books, rejecting `as_of > cutoff`. The paper decision path now trades the side with the higher net edge per bracket (`shadow_decisions.side`, migration 0032), with the `1 - p_ucb` gate, the mirrored bid ladder as its ask source, `NO_BOOK` instead of an inferred price, and the same one-BUY-per-event exposure rule; live NO execution is still blocked and the shadow rows remain the evidence it would need. `scripts/relative_value_report.py` extends the same point-in-time and book checks to ordered `YES_k + NO_j` pairs: conservative edge is `p_lcb_k - p_ucb_j - yes_ask_k + yes_bid_j - fees` (equivalently `1 + p_lcb_k - p_ucb_j - cost`), with capacity `min(ask_size_k, bid_size_j)`. Pairs are grouped by persisted `event_id`, so a v1 and v2 ladder for the same station/statistic cannot mix. It is read-only and does not imply executable depth.

## 9. Model service

### 9.1 Interface

- `GET /health` → artifact status, DB, Redis, last prediction.
- `GET /model` → champion version, metrics, promotion date.
- `POST /predict` (internal) → `{market_id, as_of}` → `Prediction`.
- `POST /reload` (internal, authenticated) → loads champion artifact.
- Publishes to the Redis Stream `predictions` and persists to Postgres.

### 9.2 Inference

1. Load champion (`joblib`/ONNX) and calibrators at startup.
2. Build features from DB/lake with `as_of`.
3. Check freshness and coverage; if anything critical is missing, return a `Prediction` with `status=degraded` and `p_lcb=0` (do not trade).
4. Predict distribution, calibrate, blend, normalize brackets.
5. Compute `p_lcb` by bootstrap/parametric.
6. Persist and publish.
7. Target latency: < 100 ms per market; batch per event.

**v0 implemented:** `scripts/predict_brackets.py` is research inference, not a service: by default it fits the empirical baseline with data up to `target-1`; with `--artifact` it loads a JSON artifact registered in `model_versions` and verifies model, lead, `data_cutoff < target`, and `artifact_sha256`; with `--ensemble-artifact` it loads a registered bundle, verifies family, version, lead, cutoff, and bundle SHA, and verifies each component against its registered `model_version` and SHA, requiring the same `data_cutoff` across all components (not the same build timestamp). In that case the run uses the artifact's cutoff and `min_samples`. It takes the ladder from the active Gamma snapshot and uses the last book's mid only if `max_book_age_seconds` (default 900) is not exceeded; an older book is persisted as `book_stale` and leaves `edge`/`edge_lcb` NULL, while the Gamma fallback has no timestamp, is used only as a price reference, and does not generate edge; if the sum of Gamma prices is inconsistent (>25%), it does not compute edge. It computes one-sided 95% Wilson `p_lcb` and `edge_lcb` per bracket; it is not a joint interval and does not cover regime error. `--persist` writes an immutable run to `prediction_runs`/`bracket_predictions` with `as_of`, `data_cutoff`, `model_version`, `config_hash`, `features_hash`, `market_price_source`, `market_price_observed_at`, and `artifact_sha256` in features/config; the Gamma fallback leaves the timestamp NULL explicitly. `as_of` is taken after reading the books, so that no observed quote falls after the prediction. The v0 registry allows building and loading baseline artifacts and ensemble bundles (`scripts/build_baseline_artifact.py`, `scripts/build_ensemble_artifact.py`), but there is still no champion/promotion or per-version metrics. The equal-weight ensemble does enter inference with `--ensemble-artifact`: it computes each component ladder, averages probabilities, and uses `p_lcb = min(p_lcb_componentes)` per bracket; it persists `model=ensemble` with components in `features_hash`/`config`. Isotonic calibration remains only in walk-forward evaluators; it did not improve GFS/ECMWF but did improve the ensemble of 3 (0.7238 vs 0.7370), but it is not applied to inference. `scripts/daily_refresh.py` orchestrates the daily flow: cutoff = last settled label, baseline artifacts and bundles per lead, registry/SHA/cutoff/lead/min_samples verification, 5-station `--shortlist`, and idempotent persistence per target/version/lead; `polyweather.target` schedules it through the daily shadow scheduler, while promotion remains human-gated.

**Challenger v0:** `scripts/challenger_report.py` cross-references settled runs with `latest_labels`, requires `model_versions.data_cutoff < prediction_runs.target_date` (PIT in SQL and defense in Python), and picks the most recent run by `(model_version,target_date,lead_days)`; a ladder with a missing label or mixed bracket units is discarded entirely so as not to score partial rows, while a label in the other unit is converted to the bracket unit, groups by version, and requires `--min-ladders` complete ladders. `src/polyweather/models/challenger.py` implements the pure ranking: Brier, then log loss, then version; `top-1` is reported but does not participate in the ordering. A challenger must beat the champion by `--min-improvement` (default 0.005). The report adds counterfactual economics per version: `src/polyweather/models/counterfactual.py` reproduces each settled bracket against the point-in-time book of `run.as_of` with the same order/fee policy, picks the best edge per event, settles with the label, and computes `n_settled`, net PnL, fees, ROI, fill rate, and slippage. It does not use `shadow_decisions` for the model gate; those rows remain as economics separate from the strategy/config. It applies `--min-settled`/`--min-net-pnl` to the probabilistic result and persists that already-gated `promote`. The report does not mutate `model_versions.status`; `--persist` adds snapshots to `model_evaluations` and requires `--family/--lead` so that the scope is unambiguous. It returns `no_champion`, `champion_underpowered`, `challenger_brier_gain`, `insufficient_improvement`, or `champion_is_best`; mutation of `model_versions.status` is left for later human approval.

**Promotion/rollback v0:** `scripts/promote_model.py` keeps the challenger as a gate and does not automate the decision: by default it only prints the plan. The champion is scoped by `(model_family, config.lead_days)`: the report accepts `--family/--lead`, the promote step derives the scope from the artifact, and the partial index of `0015_champion_scope.sql` guarantees at most one champion per path. A promotion requires `recommendation.promote=true`, `best_version` equal to the target, a settled score for the target and for the champion of that path, `status != champion`, an artifact present, and a SHA identical to the registry; it also requires `n_settled >= --min-settled` (default 30) and `net_pnl > --min-net-pnl` (default 0) for the target, so as not to promote a Brier improvement that does not survive fees/fills. `--apply --confirm-version` executes in one transaction: the previous champion of the path to `retired`, the target to `champion`, and an audit entry in `model_promotions` (migration 0014). Rollback returns to the `previous_version` of the last audited transition of the champion for that path; if there are multiple scopes it requires `--family/--lead`, and it also leaves an audit trail. `predict_brackets.py --champion` selects by `status`, `model_family`, and `config.lead_days`, and dispatches to the ensemble, baseline, or nowcast loader; if there are multiple scopes and `--champion-family` is not passed, it fails closed. `daily_refresh.py` queries the champion of `equal_weight_residual_ensemble` for each lead and uses `--champion`; if none exists, it falls back to the fresh bundle. `--ignore-champion` forces the fresh bundle for recovery/ablation.

**Drift v0 (forecast residuals):** `src/polyweather/models/drift.py` compares the recent window and the reference window of daily errors (`forecast - observed`, in °F) per station/model/lead/statistic. It requires a minimum sample in both windows; an MAE streak requires both a ratio and an absolute delta (defaults: warning 1.25× and 0.75 °F; drift 1.50× and 1.50 °F), and bias only counts if it worsens in absolute value (moving toward zero does not reduce risk). Multipliers: `ok` 1.0, `warning` 0.5, `drift` 0.0, `insufficient` 0.0 by default (configurable, fail-closed). `scripts/drift_report.py` joins `previous_daily_forecasts` with `latest_labels`, converts °C→°F, reconstructs `nowcast@15` residuals from the registered nowcast config (base forecast plus observations before the local cutoff; scope lead 1), and emits JSON per scope; it does not mutate the registry or execute orders. `preflight_orders.py --drift-json`/`--drift-latest` applies the multiplier per row: component runs require the exact scope; `ensemble` uses the minimum of the three members and requires all of them to be present; a missing or `insufficient` scope pauses the row (×0). Kelly composes the multiplier over the wager; fixed reduces `max_shares`. The file is explicit: it is not generated or scheduled automatically, its SHA goes into `config_hash`, and it includes `complete`/`filters`; `preflight_orders` rejects `complete=false` so as not to confuse a filtered report with full coverage; it also requires `end < run.as_of.date()` (no lookahead) and `run.as_of.date() - end <= --max-drift-age-days` (default 3). Missing or `insufficient` scopes pause the row. Persisting drift history and validating it forward is still pending. Smoke 2026-09-01→2026-11-09: 200 scopes evaluated (166 ok), 34 in warning/drift, with KHOU highest and KLAX lowest as the main focuses.

**Logit model-market blend v0:** `scripts/benchmark_closed.py --nowcast-cutoff 15 --blend-weights ...` combines each nowcast bracket with the normalized last-trade market probability in logit space, applies the sigmoid per bracket and renormalizes; `_logit_blend` rejects mismatched ladders. 157 closed events (2026-10-04→11-08, max price age 30): nowcast Brier 0.2010 / log loss 0.4704 / RPS 0.1410; market weight 0.5 **0.1801 / 0.3753 / 0.1141**, ECE 0.0147, top-1 0.8854; market 0.2562 / 0.4598 / 0.1471. The median-date temporal split keeps 0.5 better than both inputs on Brier/log loss/RPS. **Walk-forward OOS:** `_print_walk_forward_blend` chooses the weight only from events strictly before each target date (min 30 prior, Brier objective); n=125, blend Brier **0.1811** / log loss **0.3832** / RPS **0.1187** vs **same targets** nowcast 0.1982 / 0.4675 / 0.1417 and market 0.2576 / 0.4715 / 0.1530; ECE 0.0137 vs 0.0193/0.0061, top-1 0.8880 vs 0.8560/0.8000; 0.5 selected in 113/125, 0.25 in 12. `--blend-group station|month|regime` shows station-level log loss/RPS wins in 5/5 and Brier wins in 3/5 (KDEN 0.2385 vs nowcast 0.2103; KMIA 0.0868 vs 0.0831); both months beat both inputs on Brier/log loss/RPS. Market-entropy terciles are exploratory/post hoc (q1=0.2419, q2=0.7425, thresholds use all rows; n=42/42/41; date-cluster bootstrap 2,000): blend Brier/log loss/RPS 0.0035/0.0512/0.0025 (low), 0.1313/0.3214/0.0855 (mid), 0.4141/0.7867/0.2717 (high) vs nowcast 0.0245/0.1542/0.0240, 0.1298/0.3496/0.0946, 0.4462/0.9092/0.3104 and market 0.0011/0.0240/0.0007, 0.2874/0.5256/0.1616, 0.4900/0.8744/0.3001. High: blend is lower on all three, but its Brier delta CI includes zero vs market [−0.1480,+0.0010] and nowcast [−0.0778,+0.0141]. Mid: blend beats market on all three and nowcast on log loss/RPS, but nowcast Brier is slightly lower (0.1298 vs 0.1313; CI vs nowcast [−0.0282,+0.0296]). Low: blend beats nowcast but loses to market (CI vs market [+0.0016,+0.0031]). **Production path:** `predict_brackets --market-blend-weight W` blends the calibrated model ladder with a complete fresh normalized last-price ladder (`latest_price`, all brackets, age ≤ `--market-price-max-age-seconds`) via `blend_logit_ladders`; any missing/stale/non-positive price yields `market_blend=skip:<reason>` and leaves the model ladder untouched. It is default-off. Persisted runs record `market_blend` (weight, `last_price`, max age, applied/skipped counts, skip reasons) in the run config. The calibrated variant (beta, shrinkage 0.5, blend 0.5) on the **same 176 signals** as the raw-blend in-sample pooled run gives Brier 0.1892 vs raw blend 0.1907, log loss 0.3931 vs 0.3991, RPS 0.1214 vs 0.1211, ECE 0.0137 vs 0.0158, top-1 0.8864 vs 0.8807. Paired date-cluster bootstrap vs raw blend: Brier `[-0.0057,+0.0024]`, log loss `[-0.0145,+0.0027]`, RPS `[-0.0027,+0.0034]`; all include zero, so calibration is not shown to add value. It is exploratory because both weights were selected on this sample; the published 0.1801 (n=157) and 0.1811 (n=125) are different samples and are not the comparator here. **Decision rule:** promote only if the paired vs-raw-blend CI excludes zero for Brier and log loss and RPS is not clearly worse; otherwise this variant is inconclusive and is not tuned further. It is not adopted: the benchmark market input is L1 (normalized last trade), non-executable; last-price OOS validation, historical L2 and fees/spread are absent, and 2026 is not blind. `_print_blend_metrics` labels the L2 gap explicitly.

**Calibration window v0:** `calibration_window` filters dated calibration pairs to the last N days, excludes the target date, and keeps the expanding window when `window_days=0`; both `scripts/walk_forward.py` and `scripts/walk_forward_ensemble.py` expose it as `--calibration-window-days`. `calibrate_probabilities` clips each mapped probability to `epsilon=1e-6` before renormalizing so PAVA's exact 0/1 blocks cannot dominate log loss. Current-label 3-model ablation, n=6,704: 365 d Brier 0.7341 vs 0.7345 expanding, log loss 1.5704 vs 1.5709, ECE 0.0030 vs 0.0032; no material improvement, default stays expanding, not adopted.

**Calibration artifacts v0:** `src/polyweather/models/calibration_artifacts.py` stores a fitted isotonic, beta or temperature calibrator as canonical JSON with `model_family=probability_calibration`, its base family/models, lead, PIT cutoff, config and SHA-256. `scripts/walk_forward_ensemble.py --artifact-out PATH --model-version V` writes and registers the **final** walk-forward calibrator and refuses `--end >= 2026-11-10` and `--label-pit`; the forward holdout is never fitted. `scripts/predict_brackets.py --calibration-artifact` verifies the registry SHA, cutoff, lead, base family and base models against the loaded components, then applies `apply_calibration`: point probabilities are calibrated and renormalized, while the original `p_lcb`/`p_ucb` envelope is retained and widened if the new point escapes it. `scripts/daily_refresh.py --calibration-artifact` accepts one artifact per lead and records `model=ensemble+calibration` with the calibration version for idempotency; `--calibration-latest` auto-selects the newest registered pre-holdout artifact per lead (`data_cutoff < FORWARD_TEST_START` and `< target date`) and leaves leads without one uncalibrated. Real 3-model GFS+ECMWF+ICON lead-1 artifact: 80,560 pairs, cutoff 2026-11-08, SHA `b53e109c973a…`; metrics 2025-03→2026-11-09 n=7,360: Brier 0.7449→**0.7398**, log loss 1.6084→**1.5613**, ECE 0.0175→**0.0023**. It is inspected history and not promotion evidence; no calibration champion is set. New artifacts record `bracket_source=synthetic_local_ladder`, `ladder_radius` and `ladder_width`: `walk_forward_ensemble` scores on `local_ladder` 2 °F bands, while inference applies the map to live `catalog.brackets`; that train/serve shift is **unvalidated**, and verifying the apply path is not evidence that market-bracket calibration improves Brier.

**Market-bracket calibration v0:** `scripts/benchmark_closed.py --nowcast-cutoff 15 --calibration-artifact-out PATH --calibration-model-version V` fits an isotonic/beta calibrator over the nowcast probabilities from the **actual closed market ladders** (`catalog.brackets`), not `local_ladder`. It refuses `--end >= 2026-11-10`, requires a nowcast cutoff, records `bracket_source=market_catalog`, `base_model_family=metar_nowcast_empirical_residual`, `base_models=[--model]` and `lead_days`, and registers the artifact/SHA in `model_versions`. Real artifact `calibration-isotonic-nowcast-market-2026-11-08-highest` (1,936 pairs, cutoff 2026-11-08, SHA `b726b6c69559…`, `kinds=["highest"]`) applies through `predict_brackets --nowcast-artifact --calibration-artifact`; the KLAX 2026-11-10 smoke calibrated 11 highest brackets and skipped lowest via the kinds gate. Market-source artifacts without `kinds` are refused. `--nowcast-calibration-walk-forward` fits only prior dates (26 refits, min 500 pairs), n=176: isotonic Brier 0.2134→0.2337, log loss 0.4949→0.8436, RPS 0.1482→0.1591, ECE 0.0196→0.0099, top-1 0.8580 (worse); beta Brier 0.2134→0.2143, log loss 0.4949→0.4814, RPS 0.1482→0.1475, ECE 0.0196→0.0087, slope 1.4259→1.0193, top-1 0.8580. Beta improves log loss/RPS/ECE/slope but every delta CI includes zero and Brier does not improve. A fixed 0.5 shrinkage was selected on the same 176-event sample, so its CI is selection-biased. Nested prior-only selection (`--calibration-shrinkage-select`, Brier objective, min 30 prior events) gives Brier 0.2132, log loss 0.4877, RPS 0.1467, ECE 0.0163, slope 1.2788; every delta CI includes zero, with selected weights `0.00:11,0.25:16,0.50:8,1.00:1`. No layer is promoted; the beta artifacts `calibration-beta-nowcast-market-2026-11-08-highest` (SHA `ac8ade34…`, no shrinkage) and `...-highest-s050` (SHA `6e4a8ddf…`, `shrinkage=0.50`) are exploratory forward-shadow candidates. `apply_calibration(shrinkage=w)` blends raw and calibrated probabilities and renormalizes before resetting the bounds. The source sample is in-sample for the fit, so the benchmark's Brier/ECE is not an OOS calibration result. Ensemble calibration still comes from synthetic ladders.

**Leakage audit v0:** `scripts/leakage_audit.py` (`make leakage`) validates persisted predictions instead of trusting feature builders: `data_cutoff < target_date` and `data_cutoff <= as_of` date, stored/config `as_of` and `data_cutoff` agreement, nowcast runs not before their local cutoff, no run after the target station's local day ends, and no `bracket_predictions.market_price_observed_at` or `shadow_decisions.book_observed_at` after `as_of`. It exits non-zero on any violation. Current corpus: 42 runs / 2,244 bracket predictions, **0 violations**. Unit tests cover DST-aware target-day ends, future cutoffs, nowcast-before-cutoff and post-close runs.

**Label revisions (0019):** `settlement_labels` keeps one row per revision (`revision`), with uniqueness per identity+parser+revision. `record_label` takes an advisory lock per identity, compares the latest revision, and only inserts if value/unit/bracket/reports changed; thus a correction gets its own `computed_at`. `load_residual_points(label_as_of=...)` selects the latest revision with `computed_at <= as_of`. Historical labels already backfilled remain at revision 1; this does not reconstruct their past availability, but it prevents losing future corrections. All consumers that join labels (`training_samples`, `latest_label`, `challenger_report`, `evaluate_predictions`, `settle_shadow`, `drift_data`) select the latest revision first; otherwise a correction would duplicate rows and training weight. `training_samples(label_as_of=...)` also allows choosing the revision available at a PIT cutoff; `benchmark_closed.py --label-pit` uses it with the baseline cutoff and reconstructs `nowcast_samples` per event with as-of labels, reusing an anchor cache of METAR anchors so as not to repeat observation queries. `walk_forward.py`, `walk_forward_ensemble.py`, and `walk_forward_nowcast.py` accept `--label-pit --label-settle-hour-utc 14`; at each target they reload `training_samples(end=target-1, label_as_of=target 14:00 UTC)` instead of accumulating backfilled labels or later corrections. In the ensemble this is done per model; in nowcast only the training `observed_f` changes because the anchor does not depend on the label. Online calibration is disabled with `--label-pit` (`calibration=disabled_pit`): the pairs do not carry `computed_at` and in replay with backfilled labels would use hindsight; `raw_calibration_window` and `calibrated` are not emitted until availability is propagated per label.

**Drift forward backtest v0:** `scripts/drift_backtest.py` evaluates the signal with historical cutoffs. The default `pit` mode passes `label_as_of = cutoff+1 14:00 UTC` and `load_residual_points` filters `settlement_labels.computed_at <= label_as_of`, choosing the label in force at that instant; the detector only receives residuals with `date_local <= cutoff` and the outcome uses the most recent label of the following `horizon` days. The `retrospective` mode uses the most recent label for the detector and is descriptive only. The current DB has all historical labels with `computed_at=2026-11-10` (backfill), so `pit` has no sample; the 2026-08-01→11-02 smoke is retrospective and **does not validate PIT**. To validate for real, labels captured live must be accumulated. A synthetic smoke with 49 days and labels computed the next day produced 1 PIT scope (current MAE 2.0 F, future 10.0 F, warning), confirming that the filter and the outcome flow work when vintages exist.

**Persistent drift and schedule v0 (0018):** `drift_report.py --persist` loads `drift_reports`/`drift_scopes`; the canonical `report_hash` excludes `generated_at` so that reruns of the same cutoff do not duplicate rows, and `complete/filters` remain persisted for audit. `polyweather-drift.timer` runs daily at 14:00 UTC with `Persistent=true`, writes `artifacts/drift/latest.json`, and persists the snapshot. After writing the artifact, it updates `data_health.drift_snapshot` only if the report is `complete`; a filtered report is persisted for audit but does not mark health as healthy. The healthcheck marks warning after 36 h (optional before the first run). `preflight_orders --drift-latest` queries the latest `complete` snapshot with `end < run.as_of.date()` and within `--max-drift-age-days`; if none exists, it fails closed. `--drift-json` remains available for replay. The automated shadow path applies the same report: `shadow_fills --drift-latest` (or `--drift-json`) scales only the share cap per station/model/lead/statistic, resolves `<model>+calibration` to its base scope, pauses at multiplier 0.0, and records `drift_multiplier`/`drift_reason` on each `shadow_decisions` row (0023); `shadow_cycle` passes the latest snapshot unless `--no-drift`. If fills fail, the cycle still settles and reports already-recorded decisions, then exits non-zero; a report that matches no executable row exits 3 instead of silently producing zero trades.

**Persistent evaluations (0016 + 0017):** `model_evaluations` stores an append-only snapshot per `(model_version, window_start, window_end, evaluated_at)` with Brier/log loss/top-1, `is_best`, `promote`, current champion, reason, and counterfactual economics (settled, net PnL, fees, ROI, fill rate, slippage) and the already-gated `promote`. The report does not change the registry; `--persist` only writes these rows and requires `--family/--lead`. This provides a basis for drift and for auditing recommendations without depending on the weekly job's stdout.

**Forward evaluation v0:** `scripts/evaluate_predictions.py` cross-references `prediction_runs`/`bracket_predictions` with the latest `settlement_label` per station/day/statistic (prioritizing `nws_cli` over `metar_routine`), converts a cross-unit label to the bracket unit, discards ladders with mixed bracket units or without exactly one outcome, and reports Brier, log loss, ECE, calibration slope, top-1 and 10-bin reliability. The slope is `null` when only one outcome class is present, and near-separation can produce a very large finite slope; the reliability table is the companion diagnostic. The market comparison uses only `book` quotes with a timestamp; Gamma and `book_stale` do not count as market price. `--forward-only` fixes the start of the blind test at `2026-11-10` and rejects earlier targets. Synthetic smoke with 11 brackets: Brier 0.0040, market Brier 0.0090, skill +0.5556. The evaluator joins `model_versions` by default and excludes legacy runs unless `--include-unregistered`; the first settled target is 2026-11-10. `--aggregate` emits per-version reliability in `--json`, and `--reliability` prints it.

**Automatic labels:** `polyweather-labels.timer` runs at 06:15, 07:15, 08:15,
08:45, 09:15, 09:45 and 13:10 UTC the pair `backfill_iem.py --recent-days 3` →
`backfill_labels.py --recent-days 3`. The 06:15/07:15/08:15 attempts follow
the Central, Mountain and Pacific local-day closes, so labels appear early for
monitoring, but they are provisional. A settlement is not confirmed until the
first routine METAR of the following local day (Pacific first report ~08:53
UTC); the 08:45 labels are scoreable once that watermark appears in the live
AWC feed, while 09:15/09:45 are retries for IEM ingestion latency. A label
additionally requires routine temperatures within one hour of both local-day
edges; otherwise the station is left incomplete.
`backfill_iem --recent-days N` ends on the current UTC day (not yesterday),
because a U.S. local day closes as late as 08:00 UTC of the following day;
`shadow_cycle` passes the same one-day margin. The first command ingests METAR
IEM (network); the second computes labels from the DB. It is idempotent.
Without ingestion, `backfill_labels` would not see new observations and would
leave the forward target without a label.

**Automatic forward score:** `polyweather-forward-score.timer` runs
`scripts/forward_score.py` at 09:00, 09:30, 10:00, 13:40 and 14:40 UTC. The
first attempt uses the 08:45 labels and the live AWC post-close routine METAR
(~08:53); the score service runs `collect_metar.py` as `ExecStartPre` so this
does not depend on the collector loop phase. 09:30/10:00 are retries for IEM
latency or a missing label. The scorer
calls the evaluator with `--forward-only --forward-lock`, requires at least one
run with the `primary` role, writes the last `ok` snapshot to
`artifacts/forward/latest.json`, and records `data_health.forward_score`.
A degraded run writes `artifacts/forward/latest.degraded.json` and leaves the
last successful snapshot in place, so a scheduler tick that fires before new
labels exist cannot hide the valid gate evidence. It also requires, for every
shortlist station, a routine post-close METAR from AWC or IEM (within two
hours), so a label computed before the confirmation watermark is never scored
as final. `ok` additionally
requires a scored primary run of the required target —the latest settlement day
complete in every shortlist timezone, not UTC yesterday— with `metrics.n > 0`,
plus the 10 `station × highest/lowest` pairs of the target in
`settlement_labels` and in the predictions of the target's locked primary runs
(selected by `primary_model_version`, not run ids from the previous scored
target); `degraded` if any pair, label/ladder, confirmation, or score is
missing or stale. The healthcheck
marks it warning after 26 h.

**Weekly challenger v0:** `scripts/challenger_weekly.py` enumerates the registered `(model_family, lead_days)` paths, runs `challenger_report.py --persist` per path, and returns failure if any path fails; it does not promote. `polyweather-challenger.timer` runs on Mondays at 16:00 UTC with `Persistent=true`, after the daily refresh at 12:00 UTC, so as not to evaluate stale labels. The job writes `data_health` source `challenger_weekly` (`ok`/`degraded`) and the healthcheck marks it warning if more than 8 days pass without execution; until its first run the source is optional and does not generate a clean-deploy warning. The report still has no real forward labels, so today it persists zero snapshots.

**Intraday nowcast scheduler v0:** `scripts/nowcast_intraday.py` closes the gap between the daily cycle at 12:00 UTC and the METAR cutoff at 15:00 local. It iterates only the five shortlist stations, computes local time with `ZoneInfo`, and considers a station eligible within `[cutoff, cutoff+6 h)`; it picks the most recent registered `metar_nowcast_empirical_residual` artifact with `config.cutoff_hour=15` and `data_cutoff < target_date`, validates base model/lead, runs `predict_brackets.py --station --as-of --nowcast-artifact --persist`, parses `persisted run_id`, and launches `shadow_fills.py --persist --drift-latest` (the same scope-local multiplier as the daily paper path; `--no-drift` opts out and a missing scope fails the fill). It is idempotent per `(station_id, target_date, model_version)` by querying `prediction_runs`/`bracket_predictions`, serializes executions with an advisory lock, records `ok/error` in `data_health` (`nowcast_scheduler`; heartbeat `ok` on each check with no stations due and a critical threshold of 26 h in the healthcheck), and does not place orders. For targets at or after the forward lock's `forward_start`, it also resolves the lock's `primary_model_version`, verifies its registry SHA/config, and persists that prediction without shadow fills so the live auto-learning track and the pre-registered blind track stay separate; `--no-forward-lock` disables the second track. `polyweather-nowcast.timer` invokes it every 10 min; `--dry-run` allows reviewing the commands without writing.

**METAR nowcast v0 (research):** `src/polyweather/models/nowcast.py` anchors the partial extreme: `highest` uses `max(observed, forecast)` before 15:00 local and the observed value afterward; `lowest` uses the observed value. `scripts/walk_forward_nowcast.py` reconstructs only reports with `observed_at_utc < cutoff`, fits the same empirical residual model with train up to `t-1`, and evaluates against the final label. Result 2025-03→2026-11: at 18:00 Brier 0.1059 vs 0.7731 for the forecast (n=6,190); the 15 h cutoff was chosen in-sample and the observation timestamp is a proxy for availability, so that synthetic walk-forward is not yet a live signal or a comparison against the market; the closed highest benchmark in the next paragraph does compare against prices. `scripts/build_nowcast_artifact.py` registers a `metar_nowcast_empirical_residual` artifact with residual groups; `predict_brackets.py --nowcast-artifact` verifies family/mode/lead/cutoff/SHA, uses `--as-of` for the clock and quotes (`latest_book_quote(as_of=...)`), disables Gamma in backdated mode, and combines AWC+IEM with deduplication. Forward validation and future members are still pending.

**Closed benchmark v0:** `scripts/backfill_closed_events.py` can probe canonical slugs or discover closed events from Gamma's `weather` listing (`--discover`). Discovery filters daily-temperature titles and derives the target day from the slug and uses `endDate` for the year/fallback, so legacy slug variants (`jan-22`, `jan-23-25`, `jan-26-2024`, `new-york-city`) do not hide events. It persists closed events/markets and downloads `/prices-history` in a target−2 d→+2 d window. 2025 highest listing discovery produced 853 events / 5,970 markets / 1,385,538 points with 0 failures; all 5,970 yes-tokens have price rows at 15 min. Target dates come from the slug day; an `endDate` at the next UTC day (NYC May 12) does not shift the window. `scripts/benchmark_closed.py` takes the last YES price before the local cutoff, normalizes the ladder, and uses as target the winning bracket resolved by the market (`outcome_prices`), not the METAR label; it validates that the `resolutionSource` station matches the registry and excludes mismatches. It discards ladders whose YES sum exceeds 1.20 or whose oldest last trade exceeds `--max-price-age-min` (default 360), signals of stale/illiquid prices. Sample 2026-10-04→11-08: 161 highest events (19 Denver 2026-10-04→22 resolved at KBKF excluded), cutoff 06:00: baseline Brier 0.7783/log loss 1.7392/top-1 33.5% vs market 0.5549/1.0598/57.8%; `station_mismatch_skips=19`. It is a price benchmark, not an execution simulation; the baseline does not beat the market. KBKF is now in the registry (with METAR/labels/previous-run backfill); the expanded 2026-09-15→11-08 sample resolves 275/275 with 0 station mismatches and includes 38 KBKF events. The 34 lowest events have sums 1.3–3.0 and are left out.

**NBM baseline v0:** `scripts/backfill_previous.py --models ncep_nbm_conus --leads 1` ingested 7,630 NBM rows (5 stations × 763 days × highest/lowest, 2024-10-08→2026-11-09) into `previous_daily_forecasts`; the values arrive in °C and `training_samples` converts them to °F before fitting. On the same 161 closed highest events and 06:00 cutoff, `benchmark_closed.py --model ncep_nbm_conus` gives Brier **0.7068**, log loss **1.5617**, top-1 **42.2%**, RPS 0.6348, ECE 0.0178, calibration slope 1.2531. GFS lead1 is 0.7783/1.7392/33.5%/0.7106 and the market is 0.5549/1.0598/57.8%/0.3654. NBM is the stronger deterministic baseline but **still loses to the market**, and its slope fails the 0.85–1.15 gate.

**Persistence baseline v0:** `scripts/build_persistence_baseline.py` derives 10,440 rows (5 stations × 2 statistics × 1,044 target days, 2024-01-02→2026-11-10) where the forecast for day `D` is the observed extreme from `D-1`; the rows use `model='persistence'`, `lead_days=1`, `unit='°C'`, `source='derived_persistence'`, and `fetched_at` at local midnight of `D`. Labels use the same `source='metar_routine'` / `input_source='iem_asos'` selection and latest-revision ordering as `training_samples`. It assumes the prior-day METAR label is available then; official CLI settlement can be later, so the baseline is optimistic on availability. On the same 161 closed highest events at 06:00, `benchmark_closed.py --model persistence` gives Brier **0.8778**, log loss **2.1405**, top-1 **19.3%**, RPS 1.0489, ECE 0.0103, calibration slope 0.7686; MAE is 3.64°F (highest 4.17, lowest 3.11). It is the weakest baseline and is not promoted.

**Student-t residual with EWMA bias v0:** `src/polyweather/models/student_t.py` models deterministic forecast error as `observed = forecast + bias + scale·T(df)`. The bias is an EWMA state (default 180-day half-life); the scale uses every prior residual in the group without recency weighting. Groups are month-specific with pooled fallback and a minimum of 60 samples; `as_of` excludes the target and future labels. `benchmark_closed.py --distribution student_t` evaluates it without a second code path. Full 161 closed highest events: GFS lead1 Brier **0.7670**, log loss **1.7005**, top-1 **34.8%**, RPS 0.7206, ECE 0.0134, slope 0.9127; NBM lead1: 0.7244/1.5953/36.7%/0.6656, ECE 0.0075, slope 1.0188. The configuration was selected on the first half (2026-10-04→10-20, 68 events) by log loss under a 0.85–1.15 slope gate. The 93-event second half (2026-10-21→11-08) is the **only blind result**: GFS empirical 0.7899/1.7985/32.3%/0.7410, ECE 0.0183, slope 0.9989; GFS t 0.7855/1.7883/35.5%/0.7671, ECE 0.0129, slope 0.8344; NBM empirical 0.7053/1.5568/45.2%/0.6230, ECE 0.0296, slope 1.3468; NBM t 0.7393/1.6417/33.3%/0.6616, ECE 0.0125, slope 1.1291; market 0.5415/1.0563/59.1%/0.3692. GFS t vs empirical: ΔBrier −0.0044, Δlog loss −0.0102, Δtop-1 +3.2 pp, ΔRPS +0.0261; its 0.8344 slope fails the gate. NBM t vs empirical: ΔBrier +0.0340, Δlog loss +0.0849, Δtop-1 −11.8 pp, ΔRPS +0.0386; its 1.1291 slope passes. On the full sample GFS t improves Brier/log loss/top-1/ECE versus GFS empirical, and both slopes pass, but loses RPS; NBM t loses Brier/log loss/top-1/RPS and only improves ECE/slope. It is not promoted. EMOS remains blocked by the absence of a historical ensemble archive (`forecast_runs` starts 2026-11-10).

With `--nowcast-cutoff` the same script builds point-in-time METAR anchors for all historical samples, fits the nowcast model with train strictly before each target, and compares it with the market at the same cutoff. 161 highest events (36 days × 5 stations minus the 19 Denver KBKF), target resolved by the market: 15:00 nowcast Brier 0.2061/log loss 0.4751/top-1 85.1% vs market 0.2598/0.4652/78.3%; 18:00 0.0169/0.1307/100% vs 0.0086/0.0229/99.4%. There is no uniform edge: at 15:00 it wins Brier/top-1 but loses log loss; at 18:00 the market wins Brier/log loss. With `--max-price-age-min 30` (n=157, 4 skips) KDEN n=17 remains; it is not stale >30 min, but it is a pocket of 17 events. It is not economic edge: normalized last-trade prices, without fees/spread/fills and the observed timestamp is a proxy for availability. `station_mismatch_skips=19`; `stale_price_skips=0`; 36 days of the same regime/5 stations. `--nowcast-group regime` (157 events; market-entropy q1=0.2365/q2=0.7784, n=53/52/52; date-cluster bootstrap) shows the edge is not uniform: mid Brier 0.1299 vs market 0.2906 (delta CI [−0.2541,−0.0657]); high 0.4525 vs 0.4818 (CI [−0.1223,+0.0627]) but log loss 0.9170 vs 0.8440 and RPS 0.3080 vs 0.2827; low 0.0241 vs 0.0010 (CI [+0.0192,+0.0275]). A post-hoc nested 270-event expansion with KBKF (2026-09-15→11-08; 275/275 checked settlement, 0 station mismatches, 38 KBKF baseline / 37 nowcast, 5 skipped: 4 stale and 1 without a 15:00 market ladder for KBKF 2026-09-17) gives Brier 0.2349 vs 0.2902, log loss 0.5223 vs 0.5194, top-1 85.2% vs 77.4%, RPS 0.1514 vs 0.1602, ECE 0.0185 vs 0.0104, slope 1.4065; mid (n=90) is 0.2348 vs 0.3485 (Brier delta CI [−0.2108,−0.0227]), low's CI becomes [−0.0065,+0.0353] (includes zero), and high remains non-significant. It is **not uniformly station-robust**: KBKF/KDEN/KMIA support, KLAX/KSEA lose log loss, and KHOU is mixed. The expansion is nested/post-hoc, not independent validation; the 161/157-event result remains the G2 headline and this is not a promotion claim.

**Temperature scaling diagnostic:** `LadderTemperatureCalibrator` in `src/polyweather/models/calibrate.py` fits one temperature on complete prior ladders by minimizing mean log loss, and `benchmark_closed.py --nowcast-temperature` applies it walk-forward. On the 270-event sample it selects 0.70/0.75 for 236 events and 1.00 for 34: Brier 0.2277 vs 0.2349 base, log loss 0.4741 vs 0.5223 (market 0.5194), RPS 0.1426 vs 0.1514, ECE 0.0056 vs 0.0185, slope 1.0115 vs 1.4065, top-1 85.2%. A date-cluster bootstrap (2,000) gives temperature-vs-base deltas: Brier [-0.0154,+0.0010] (includes zero), log loss [-0.0763,-0.0176], RPS [-0.0150,-0.0020]. It is a post-hoc diagnostic, not promotion; KSEA degrades (Brier 0.5152 vs 0.4968, log loss 0.9931 vs 0.9667, ECE 0.0248 vs 0.0185, slope 0.791 vs 1.106), the high-entropy tercile worsens, the late half intervals include zero, per-station T is worse pooled, and forward A/B is missing.

**Economic sensitivity v0 (research):** `src/polyweather/models/economics.py` and `scripts/benchmark_closed.py --economic` select at most one YES bracket per event with `model_p - fill - fee >= --min-edge`, fill = raw price + `--spread-cents` rounded up to the cent, fee `0.05·p·(1-p)`. Closed events use `/prices-history` at **15 min**, so the audit applies `--price-lag-sec 900`. With 30 min of freshness, +5¢, 5% fee, and 900 s lag: point p 159 events, 55 trades, 65.5% wins, ROI +48.5%; `--economic-lcb` (Wilson 95%) 57 trades, 68.4%, +41.3%; +2¢ 67 trades, 59.7%, +46.2%; monthly split point +55.8%/+30.3%. **It is not an executable backtest:** `/prices-history` does not preserve bid/ask or depth, the fill is an assumption, the cutoff/threshold/LCB were chosen in-sample, and the price is still the last trade of a 15-min bar. The operational conclusion remains not to trade until forward L2 and paper fills are captured.

**Paper fills L2 v0.4:** `src/polyweather/models/economics.py:paper_fill_asks` sorts the asks, buys up to `max_shares` and `max_price`, and charges `0.05·shares·p·(1-p)` per level. `src/polyweather/execution/strategy.py:plan_buy_order` is the only strategy→order path: it caps at `min(0.999, p_lcb)`, rounds to the book tick, caps quantity to `max_depth_fraction` (default 10%) of visible depth and to depth within `max_impact_ticks` (default 2) of mid, requires visible depth ≥ `min_order_size`, computes `expected_edge`, and emits a candidate LIMIT IOC `OrderIntent`. It also **enforces** `expected_edge >= min_edge` and returns no plan (reason `edge_below_min`) otherwise, so no caller can submit an order the policy would reject; that gate decides only plan existence and never the limit price, the ladder walk or the quantity, which lets shadow reporting rebuild a below-gate fill with a zero-edge policy for its `NO_EDGE` counterfactual. `src/polyweather/execution/sizing.py:size_order` sizes with the point probability `p` (the bound is the gate, not the wager) and recomputes the unit cost from the fill at the returned share count, clamping the final size to its own fill cost; the probe is the maximum-size plan and may be below the gate, so the sizing path applies `min_edge` to the resized plan, not to the probe. `src/polyweather/execution/paper.py:execute_paper` consumes the same intent against the ladder. `scripts/shadow_fills.py` takes a persisted `prediction_run`, looks for the full book in `book_snapshots` with `observed_at <= as_of`, requires freshness, and uses that plan (`logic_version=6`, which evaluates both sides). At `book_observed_at` it requires a point-in-time `market_snapshots` row with `accepting_orders=true`/`closed=false`, and rejects crossed, closed or (optionally) wide-spread books (`--max-spread-cents`); the YES side additionally requires a **two-sided uncrossed** book with positive best-level sizes. Per bracket it prices YES (`p`, gate `p_lcb`, stored asks) and NO (`1 - p`, gate `1 - p_ucb`, the mirror of the YES bid ladder: `NO ask = 1 - YES bid`, fee on the NO price) and keeps the higher `net_edge` after fees (`_preferred_side`, ties stay YES). The collector subscribes only YES tokens, so a NO ask is never read from a NO book: when the book has no usable bid the row is counted as `NO_BOOK` and the NO side is skipped (`missing_ucb` when the run has no `probability_ucb`). Without a plan or fill for either side it remains `no_fill`. Brackets are grouped by `event_id` (fallback station/statistic/date) and only the event's highest `net_edge` remains `BUY`; the other `BUY`s become `DUPLICATE_EVENT`, so that correlated positions are not counted as independent. `--persist` inserts idempotent rows into `shadow_decisions` with a config hash and the traded `side`; the summary reports `buy_sides`, `executable_no_books` and `no_side_skipped`. `scripts/settle_shadow.py` updates `outcome`, `settled_at`, and `pnl` (BUY only) from the latest label, CLI before METAR, and requires **exactly one winning bracket per group `(run_id, event_id/fallback)`**; groups with 0 or >1 winners (incomplete/overlapping ladder) or incompatible units are skipped. The stored `outcome` is "the traded side won": `settled_won` flips the bracket result for a NO row, so a NO buy pays when its bracket loses. `scripts/shadow_cycle.py` chains recent labels (`backfill_iem` + `backfill_labels`, a 3-day window ending on the last complete day per station to exclude a partial label from the current day), collector with `--target-date` for highest+lowest, `daily_refresh --force` to create a new run at decision time, `shadow_fills --statistics highest --persist` for the last ensemble lead-1 runs per station, and `settle_shadow`; `--dry-run` prints the pipeline without network/DB. `shadow_fills` evaluates only `highest` by default: the observed `lowest` books have asks of 0.001 with high depth and are not executable; `--statistics highest,lowest` is opt-in. Synthetic smoke run 27/KLAX 84-85°F and 86-87°F: asks 0.06/0.08, one `BUY` and one `DUPLICATE_EVENT`; persist 2, rerun 0; label 85°F → P&L 46.859 and duplicate without P&L; a synthetic run with two overlapping brackets in the same event gave `invalid_groups=1`, `candidates=0`, without P&L. Smoke of the real cycle with target 2026-11-10: 376 reports, 30 labels, run 53, 55 highest brackets, 0 BUY. Test rows deleted. 2026-11-11 nowcast audit (5 runs, 110 rows): 85 `one_sided_book`, 0 crossed/closed/wide-spread, 25 `no_fill`, 0 BUY; the earlier run-328 @0.001 BUY was one-sided and is rejected. The script does not place orders. The real book sample is still from a single cutoff; cron/deployment and more forward days are needed for defensible P&L.

**Forward microstructure v0:** `scripts/forward_microstructure.py` uses the same latest eligible primary run per station/statistic as the forward scorer, loads the latest full book at the station-local cutoff, floors the limit to the venue tick, and walks the asks under `probability_lcb`. A future cutoff is `future_cutoff` and never loads a current/future-as-of book. It reports visible depth, raw depth at the limit, the 100-share fill with every consumed level, and policy capacity: 10%/25% of visible depth capped by depth within 2 ticks of mid; `paper_fill_asks` retains per-level fills for this audit. Evidence 2026-11-10 highest: 5 runs, 55/55 fresh books at cutoff (max age 284.5 s), one bracket with raw L2 depth (KSEA `54-55°F`: limit 0.822, 100 shares at 0.57346 over 5 levels, fee 1.21497, raw depth at limit 234.84 shares / 156.54 notional). That bracket had **0 deployable capacity**: mid 0.412, spread 0.228 (228 ticks), no asks within 2 ticks of mid, so `capacity_10pct=capacity_25pct=0`; depth within 2 ticks of best ask was 40.4. The 100-share fill is a raw L2 walk, not a policy-compliant size. Other 45 `no_limit`, 9 `no_depth`, no missing/stale. On 2026-11-10 the `--statistics highest,lowest` audit found all 55 lowest books stale (last capture 14:51 UTC; 19k–30k s old) because the old loop captured only `highest`. The loop now runs `collect.py --kind both` every 240 s on a fixed cadence. After restarting the daemon, live cycles started at 15:05:40 and 15:09:40 UTC (exactly 240 s apart), each capturing 110 books (55 highest + 55 lowest) with 0 failures. Cutoff validation for `lowest` is still pending. This is one target, not an edge estimate; latency, queue position and multi-day capacity remain unmeasured.

**Shadow cycle v0.2:** `scripts/shadow_cycle.py` runs `daily_refresh --build-only` (warms/verifies artifacts without persisting), then `collect.py --target-date <target> --kind both` for **each target in the horizon**, then `daily_refresh --force` to create decisions with freshly captured books, and finally `shadow_fills` for one ensemble run per target date (most station/ladder coverage, then freshness); `settle_shadow` settles only up to the cycle date, then `shadow_report --end <last target in the horizon> --json-out artifacts/shadow/report-<target>.json` writes the pooled report after settlement (`--skip-report` opts out); the report includes `start`/`end` metadata and is written atomically. The scheduler treats decisions plus a readable report whose `end` covers the expected horizon as the completion marker and reruns a missing, partial or short report. Invariants: a local label is only computed if its local day has already ended; the YES token is taken from `outcomes` (`Yes`/`No`), never by position; a new BUY is suppressed when any run already holds that event for the target across runs/models; an inference run without persisted rows returns an error instead of pretending success. Evidence 2026-11-10 (horizon 2, targets 11-10/11): commands in order, runs 61/62, fresh books, and paper fills; it is not evidence of edge. Label revisions are reconciled by `settle_shadow --resettle`, which persists the chosen `settlement_label_id` and sets `settled_at` to that label’s `computed_at`; it rewrites only changed rows (outcome, label id or timestamp).

### 9.3 Artifacts

```
artifacts/
  emos/
    station=KLGA/lead=0/model_version=.../model.joblib
  calibration/
    station=KLGA/type=beta/model_version=...
  blend/
    station=KLGA/model_version=...
  registry.json
```

- v0 implemented: `artifacts/models/<model_version>.json` (canonical JSON, no joblib) + a row in `model_versions` with `artifact_sha256`; `scripts/build_baseline_artifact.py` builds and registers a baseline, `scripts/build_ensemble_artifact.py` registers an `equal-weight-residual-ensemble` bundle that references the SHAs of its components and registers `data_cutoff`/`lead_days` per component, and `scripts/build_nowcast_artifact.py` registers `metar_nowcast_empirical_residual` with groups per cutoff; `predict_brackets.py --artifact|--ensemble-artifact|--nowcast-artifact` verifies the SHA against the registry and, in the bundle, also each component. The `emos/calibration/blend/registry.json` layout above remains the v1 goal.
- Semantic `model_version`: `emos-2026.11.1+cal.3+blend.2`.
- v1: `git_sha`, `data_snapshot_id`, `metrics`; v0 `status` remains `research`.
- Never overwritten; a new version is created.

## 10. Deployment

```yaml
# docker/compose.yaml (schema)
services:
  postgres:
    image: timescale/timescaledb:latest-pg16
    volumes: [pgdata:/var/lib/postgresql/data]
  redis:
    image: redis:7-alpine
    command: ["redis-server", "--appendonly", "yes"]
  collector:
    build: .
    command: ["python", "-m", "polyweather.services.collector"]
    depends_on: [postgres, redis]
  model:
    build: .
    command: ["python", "-m", "polyweather.services.model_service"]
    depends_on: [postgres, redis]
  trader:
    build: .
    command: ["python", "-m", "polyweather.services.trader"]
    depends_on: [postgres, redis]
    env_file: [.env.trader]
  evaluator:
    build: .
    command: ["python", "-m", "polyweather.services.evaluator"]
    depends_on: [postgres, redis]
  prometheus:
    image: prom/prometheus
  grafana:
    image: grafana/grafana
```

- `.env` is never versioned.
- `trader` on a restricted network; only egress to Polymarket and DB/Redis.
- Daily Postgres backups; Parquet synchronized.
- NTP/systemd-timesyncd for the clock.
- JSON logs to stdout; retention 30 days.

**Current user-systemd automation:** `polyweather.target` is the single entry point for the paper/shadow control plane. It pulls in Postgres, the collector, WSS, the daily shadow scheduler and every scheduled timer (nowcast, labels, prices, forward audit/score, drift, challenger and health). Every unit declares `PartOf=polyweather.target`, so `make stop` and `make restart` propagate to the whole group; `make status` shows the target, enabled timers and freshness. The target never starts a live execution path: model promotion/rollback and live trading remain explicit, human-gated commands.

## 11. Security

| Area | Control |
|---|---|
| Keys | Secret manager/env; never logs; rotation |
| Wallet | Hot wallet with a limit; owner key offline; manual withdrawals |
| API | API key with minimum permissions; IP allowlist if available |
| Orders | Rate limit; max notional; kill switch |
| Data | Schema validation; slug/string sanitization |
| Dependencies | Pin + lockfile; audit; minimal images |
| Access | SSH keys; no password; 2FA on Polymarket/email |
| Audit | Every order/prediction with `model_version` and `prediction_id` |

## 12. Testing

| Level | What it tests | Tools |
|---|---|---|
| Unit | METAR/CLI/HKO parser, brackets, rounding, fees, Kelly, limits | pytest, hypothesis |
| Golden | Real cases per station; official resolutions | fixtures |
| Integration | Gamma/CLOB clients, WSS reconnect, rate limits | respx/pytest-httpx, mocks |
| Replay | Historical data → predictions → backtest | versioned dataset |
| Model | Calibration, leakage, drift | walk-forward |
| Live | Instrument/order smoke test; paper | testnet/small size |
| Chaos | API down, stale, 429, clock skew, DB down | fault injection |

**Rule:** no CI test calls real APIs. Recorded fixtures are used; live smoke tests are manual/controlled.

## 13. Observability

### 13.1 Metrics

- `pw_data_lag_seconds{source,station}`
- `pw_prediction_latency_seconds`
- `pw_prediction_age_seconds{market}`
- `pw_market_spread_bps{market}`
- `pw_order_latency_seconds`
- `pw_order_rejects_total{reason}`
- `pw_fill_ratio`
- `pw_position_notional{station}`
- `pw_pnl_daily`
- `pw_drawdown`
- `pw_brier_rolling{station}`
- `pw_calibration_slope{station}`
- `pw_model_version_info{version}`

### 13.2 Alerts

| Condition | Severity | Action |
|---|---|---|
| METAR stale > 90 min | warning | Reduce size |
| METAR stale > 2 h | critical | Pause station |
| Forecast stale > 12 h | warning | Reduce |
| Book stale > 60 s | critical | Cancel quotes |
| Spread > 20¢ with position | warning | Do not open |
| Drawdown > 5% | warning | 50% size |
| Drawdown > 10% | critical | Halt |
| Order reject rate > 10% | critical | Pause |
| Auth failure | critical | Halt |
| Balance mismatch | critical | Halt |
| Rule hash change | warning | Pause market |

### 13.3 SLOs

- Trader uptime: 99.5% monthly.
- Prediction latency: p95 < 500 ms (batch), p95 < 5 s from METAR.
- Book freshness: p95 < 5 s.
- Order ack: p95 < 2 s.
- Zero orders after cutoff.

## 14. Failure modes and degradation

| Failure | Detection | Behavior |
|---|---|---|
| Gamma/CLOB down | health check | Retries; no new orders; cancel quotes |
| WSS disconnected | heartbeat | Reconnect with backoff; REST resync; pause |
| Missing METAR | freshness | Model uses the last observation; reduces size; does not open on affected brackets |
| Missing forecast | coverage | Model falls back to persistence/climatology; reduces size |
| Incomplete book | validation | Do not trade that bracket |
| DB down | health | Trader continues with cache; no new predictions; alert |
| Redis down | health | Trader uses local cache; stale predictions → pause |
| Model does not load | startup | Do not start the trader; alert |
| Order rejected | exec event | Limited retry; no loop; alert |
| Partial fill | exec event | Reconcile; do not assume a full fill |
| Position discrepancy | reconciliation | Halt; manual review |
| Rule change | hash | Pause market; review parser |
| Clock skew | NTP | Halt; correct |

## 15. Architecture decisions (ADR)

| ADR | Decision | Reason | Consequence |
|---|---|---|---|
| ADR-001 | Direct Polymarket market WebSocket + in-repo fill engine | Drops the heavy `nautilus_trader` dependency and its L2-delta storage; the venue protocol and the fee contract are already documented and tested | One fewer runtime; the harness is ours to maintain |
| ADR-002 | Model in a separate service | Avoids blocking the trader; research/live parity | Prediction interface |
| ADR-003 | Postgres + Redis + Parquet | Relational + streams + lake | More components, but simple |
| ADR-004 | Thin strategy | Fewer bugs; testable | Depends on predictions |
| ADR-005 | Maker-first | High fees | Risk of no-fill/adverse selection |
| ADR-006 | 5 US stations v1 (data baseline) | US backfill (IEM/NBM/HRRR) is simpler; observed liquidity is NOT superior | Less diversification/volume; expand internationally with G2/G3 |
| ADR-007 | Explicit redemption in v1 | The adapter exposes PositionClient; automating it adds operational risk | Controlled operation; evaluate automation in phase 6 |
