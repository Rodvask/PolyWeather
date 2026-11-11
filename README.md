# PolyWeather

Research and execution bot for Polymarket daily temperature markets, built on NautilusTrader.

**Status:** phase 0 (foundations) validated with live data; **phase 1 started** with point-in-time Postgres, Gamma/CLOB/METAR collectors and forward WSS for quotes/trades, official NWS CLI collector for Polymarket US, price backfill, ensemble forecasts and 214 closed events; **phase 2 started** with residual baseline, climatology, walk-forward, GFS+ECMWF+ICON ensemble, point-in-time METAR nowcast with artifact and inference, ensemble calibration, benchmark against the closed market (baseline and nowcast), per-bracket probabilities on live ladders, ensemble inference and orchestrated daily refresh; **phase 3 started** with persisted L2 paper fills, settlement of shadow decisions, manual daily cycle and Nautilus harness for IOC fill/settlement with `BinaryOption`, real L2 replay, multi-event replay, shadow L2 reconciliation and feed gap/latency report; **phase 4 started** with local daily scheduler with lock/health, guard for existing runs, local healthcheck, collector loop and webhook alerts, deployed as systemd user services (uptime and runbooks still missing); **there is no live execution**. In 161 highest events with aligned settlement (the 19 Denver events from 2026-10-04→22 resolved at KBKF are excluded), the baseline loses against the market; the nowcast has no robust edge: at 15:00 it wins Brier/top-1 but loses log loss, and at 18:00 the market wins Brier/log loss (top-1 100% vs 99.4%). It is still not an economic edge because it uses normalized last-trade prices, without fees/spread/fills or executable validation. Gate G0 remains open on the real fee, paper order with account and redemption; L2 paper fills are already persisted and settled. The next milestone is a conservative economic backtest and forward validation, while completing the data platform (Redis, lake, backfills and forecast vintage).

## Quick start

Requirements: Git, Docker with Compose, Python 3.13-3.14 and, optionally, [`uv`](https://docs.astral.sh/uv/). The setup uses `venv` + `pip` if `uv` is not installed. Timer automation uses user systemd on Linux; it requires neither `sudo` nor trading keys.

```bash
git clone https://github.com/Rodvask/PolyWeather.git
cd PolyWeather
cp .env.example .env

# Linux: installation + Postgres + systemd timers
make start

# Let the first collectors and schedulers cycle run (a few minutes);
# then check freshness:
make health

# macOS / without systemd: installation and manual run
# make setup
# make run
```

`make setup` is idempotent: it creates `.env` if missing, starts Postgres on `127.0.0.1:5433`, installs dependencies and applies migrations. It does not overwrite an existing `.env` or place live orders. `uv.lock` is versioned so that installation with `uv` is reproducible. `make services` is only needed on Linux; without systemd, use `make run` and the operation commands in this README. On Linux, `make start` is equivalent to `make setup` + `make services`.

| Command | Use |
|---|---|
| `make setup` | Full local installation |
| `make services` | Installs and enables Postgres and the systemd timers |
| `make health` | Checks freshness once the collectors/schedulers have run |
| `make run` | Collectors in the foreground |
| `make nowcast` / `make shadow` | One manual tick of nowcast/shadow cycle |
| `make status` | Automation target, timers and current data health |
| `make stop` / `make restart` | Stop or restart the full automation target |
| `make test` / `make lint` | Verification before a PR |

No API keys are needed for the public collectors. `ALERT_WEBHOOK_URL` is optional. To contribute, see [CONTRIBUTING.md](CONTRIBUTING.md); to report a security issue, see [SECURITY.md](SECURITY.md). License: [MIT](LICENSE).

## Thesis

The edge is not in "predicting the weather better" than the market. Public evidence shows that the average price of these markets is a very hard forecaster to beat. The plausible edge lies in four layers that the market usually processes poorly:

1. **Model the settlement rule exactly**, not the generic weather extreme. Most Polymarket.com events settle with the **maximum or minimum** of the **routine METAR** reports for the local day; only lines starting with `SPECI` are excluded (unlabeled lines count as routine). If the datum is missing, the fallback is Weather Underground and then the lowest bracket. It is a different statistic from the one used by Kalshi (CLI), Weather Underground or public forecasts. **The station/source is validated per event:** Denver resolved at KBKF (Buckley SFB) from 2026-10-04→22 and later at KDEN; do not assume continuity.
2. **Intraday update**: each new METAR changes the distribution of the remaining extreme; the market can be slow to reprice, especially in illiquid brackets.
3. **Microstructure**: documented taker fees `0.05 × C × p × (1-p)`, wide spreads, little depth and 25% rebates for makers. The real weather fee **is not confirmed** (Gamma returned `fees` empty); the native `PolymarketFeeModel` does match the formula offline on a taker order (`tests/test_nautilus_fee.py`), but a real fill remains to be reconciled.
4. **Source/station/date divergence**: LaGuardia vs Central Park, O'Hare vs Midway, local day vs LST day, METAR corrections, rule changes.

The golden rule: **if the model does not beat the market out of sample, it does not trade with takers.** It can keep researching, trade only as a maker, or close the project.

## Verified facts (2026-11-10)

| Fact | Evidence |
|---|---|
| Polymarket.com daily temperature markets are CTF **v1** | `version: "v1"` in Gamma and CLOB for the observed markets; `marketProtocol: null` is not the filter |
| The native NautilusTrader loader loads a weather market | `PolymarketDataLoader.from_market_slug` returned a `BinaryOption` (`pUSD`, tick 0.001, size 5); its `expiration` is Gamma's `endDate` (12:00Z of the target day), **before** settlement |
| Catalog and ladders | 188 current/future events, 2,068 brackets, 0 ladder errors; 226 events / 2,486 brackets in total |
| Market metadata | 188 events / 2,068 brackets: 100% v1, min size 5, tick 0.001/0.01, negRisk true, feesEnabled true, maker/takerBaseFee 1000, acceptingOrders true; 0 anomalies (`scripts/market_metadata.py`) |
| 30d volume | Shortlist 5/5 ≥$10k/day (LA ~$39.0k, Houston ~$35.8k, Denver ~$30.5k, Seattle ~$30.1k, Miami ~$45.2k); NYC ~$57.5k, Atlanta ~$35.3k, London ~$61.2k and Hong Kong ~$92.0k compared; `scripts/volume_report.py` |
| Spread/depth (snapshot) | 5/5 shortlist ≤5¢ median: LA 1.70¢, HOU 1.95¢, DEN 0.60¢, SEA 0.60¢, MIA 1.30¢; median top depth 49-191; `scripts/spread_report.py` (single cut) |
| WSS market channel | Native data client + `DataTester`: `QuoteTick` 0.48/0.51 and managed book (19 bids / 29 asks, `update_count` 49→51) in 20 s; reconnected after an initial reset |
| Forward WSS collector | `scripts/collect_wss.py` discovers the **current + next event** per city/kind using **each city's local date** (not UTC, to avoid losing the event still active after UTC midnight), uses the native data client and persists ticks in batch from a dedicated writer with Postgres reconnection; current discovery: **20 events / 220 tokens**, no daily rollover gap; initial 45 s smoke: **854 quote ticks**, 0 trades, `data_health.wss=ok`; append-only table with dedupe by `(token_id, observed_at, ...)`; `polyweather-wss.service` restarts every 6 h to rediscover ladders |
| Polymarket.com settlement | Source declared per event in `resolutionSource`/description. Most use routine METAR from `aviationweather.gov`; there are station/source exceptions (Denver 2026-10-04→22: NOAA KBKF, not AWC KDEN). Rules: only `SPECI` lines are excluded; local day; tenths from the `T` remark; half-up; maximum or minimum depending on the event |
| Parser against resolutions | 69/69 UMA resolutions confirmed in the aligned subset (highest and lowest, 5 stations, Nov 2-8), 0 mismatches. **Does not cover** the 19 Denver events 2026-10-04→22 resolved at KBKF; the sweep already derives the station from `resolutionSource` and counts `station_mismatch`, but does not validate non-METAR sources. Additional audit `scripts/audit_settlement_alignment.py`: **161/161** highest winners of the benchmark (2026-10-04→11-08) contain the METAR label value, 0 mismatches; the value is compared against the bracket range because `settlement_labels.bracket` is empty |
| Polymarket US settlement | NWS CLI; day in local standard time; 5 cities; separate product |
| Weather fees | Documented: taker `0.05 × C × p × (1-p)`, maker 0, 25% rebate; native `PolymarketFeeModel` validated **offline** on a taker order with pUSD (`p=0.5,qty=100` → 1.25; `p=0.1` → 0.45; `p=0.71` → 1.0295) and matches `paper_fill_asks`; **not verified** with a real fill/reconciliation (`tests/test_nautilus_fee.py`) |
| Minimum size / tick | 5 shares; tick 0.001 or 0.01 depending on the bracket (not uniform) |
| Observed liquidity | ~$501k 24 h volume and ~$3.8M liquidity in current/future events; lower bounds |
| PIT persistence | Postgres 16: 188 events / 2,068 markets / 110 book rows (55 tokens × two cuts); a refetch with changed liquidity, volume, prices and `updatedAt` kept 188/2,068 because the hash uses a stable projection; the full `raw` is preserved; books do accumulate by timestamp; `scripts/collect.py` |
| Live METAR | 124 reports/24 h across 5 stations; second run inserted 0; `report_type` and `is_correction` persisted; `scripts/collect_metar.py` |
| METAR archive | 147,233 IEM reports (2024-01-01→2026-11-09) across 5 stations; type 3 `routine` and type 4 `speci` separated at ingestion; 24 rows without `temp_c`; re-run 0 new inserts; `scripts/backfill_iem.py` |
| Daily labels | 10,440 labels (5 stations × 1,044 days × highest/lowest, 2024→2026-11-09); 0 duplicates; on 2026-11-08 the 10 computed brackets match the UMA winners (`88-89°F` KLAX highest, etc.); `scripts/backfill_labels.py` |
| METAR nowcast | Point-in-time partial extreme with local reports `< cutoff`; GFS lead1, 5 stations, 10,260 samples. MAE highest 2.297°F forecast → 0.467 at 15:00 → 0.019 at 18:00; lowest 2.997°F → 0.583 at 12:00 → 0.474 at 18:00. Walk-forward brackets 2025-03→2026-11, n=6,190: cutoff 15 Brier 0.2515 vs 0.7731, top-1 0.841; cutoff 18 Brier 0.1059 vs 0.7731, top-1 0.942. Artifact `nowcast-gfs-15h-2026-11-09` (10,260 samples, 130 groups, sha `658ab1f4be7d…`) registered as `metar_nowcast_empirical_residual`; `predict_brackets.py --nowcast-artifact` verifies family/lead/cutoff/SHA, uses `--as-of` for quotes and disables Gamma in backdated runs; AWC+IEM with deduplication. Synthetic KLAX smoke: highest 1.000 at `74-75°F`, lowest 0.957 at `68-69°F`. The 15 h cutoff was chosen in-sample; observed timestamp as availability proxy; the synthetic walk-forward does not compare against the market, but the closed highest benchmark does (next row); forward validation is missing. `src/polyweather/models/nowcast.py`, `src/polyweather/features/nowcast.py`, `scripts/build_nowcast_artifact.py`, `scripts/walk_forward_nowcast.py` |
| Historical prices | CLOB `/prices-history`: 110 tokens, 194,086 points (2026-11-08→10; 0.0005–0.69); re-run 0 inserts; window ≤7 d at 1 min; `scripts/backfill_prices.py` |
| Closed events | 214 events (180 highest from 2026-10-04→11-08 + 34 lowest from 2026-11-02→08; 5 stations), 2,354 markets and 631,166 price points (15 min, window target−2 d→+2 d); backfill without failures; `scripts/backfill_closed_events.py`. The 34 lowest ladders have YES sum 1.3–3.0: they are stale and are not used for the benchmark. |
| Closed benchmark | 161 highest events (2026-10-04→11-08; 19 Denver 2026-10-04→22 resolved at KBKF excluded due to station mismatch), local cutoff 06:00, target = market-resolved winning bracket: GFS lead1 baseline (Laplace smoothing 1) Brier **0.7783**, log loss **1.7392**, top-1 **33.5%**; market normalized from YES prices Brier **0.5549**, log loss **1.0598**, top-1 **57.8%**; `station_mismatch_skips=19`, `stale_price_skips=0`; discards ladders with YES sum >1.20 or last trade >360 min; the baseline **does not beat** the market; `scripts/benchmark_closed.py` |
| Nowcast benchmark | 161 highest events (36 days × 5 stations minus the 19 Denver KBKF), market-resolved target and METAR walk-forward nowcast at the same cutoff. 15:00 local: nowcast Brier **0.2061**, log loss **0.4751**, top-1 **85.1%**; market Brier **0.2598**, log loss **0.4652**, top-1 **78.3%**. 18:00: nowcast Brier **0.0169**, log loss **0.1307**, top-1 **100%**; market Brier **0.0086**, log loss **0.0229**, top-1 **99.4%**. There is no uniform edge: at 15:00 it wins Brier/top-1 but loses log loss (KDEN helps, KHOU loses); at 18:00 the market wins Brier/log loss. With `--max-price-age-min 30` (n=157, 4 skips) KDEN n=17 holds: the 15:00 pocket is not stale >30 min, but it is only 17 events. `station_mismatch_skips=19`, `stale_price_skips=0`. It is not an economic edge: normalized last-trade prices, without fees/spread/fills, observed timestamp as proxy; lowest excluded (YES sum >1.20 or trade >360 min). `scripts/benchmark_closed.py --nowcast-cutoff 15` **Lowest (same protocol):** only 5 baseline ladders and 1 nowcast after filters; baseline Brier 0.7602/RPS 0.5990 vs market 0.3717/0.1979; nowcast n=1 Brier 0.0727 vs market 0.0285; calibration with 11 pairs not interpretable. Not expanded to production. |
| Economic sensitivity | `benchmark_closed.py --economic`: one YES per event, raw price + spread rounded to the cent, taker fee `0.05·p·(1-p)`. Closed events with `/prices-history` fidelity 15 min → lag **900 s**. Config 30 min freshness, +5¢, fee 5%: point p **55 trades, 65.5% wins, ROI +48.5%**; `--economic-lcb` (Wilson 95%) **57 trades, 68.4%, +41.3%**; +2¢ point 67 trades, 59.7%, +46.2%; split point +55.8% (Oct, 44) / +30.3% (Nov, 11). **Not an executable edge:** there is no historical L2, fill/depth is an assumption, cutoff/threshold/LCB are in-sample and the price is the last trade of a 15 min bar; it requires forward L2 and paper fills before trading. `--economic-sweep` adds a spread (2/5/10¢), fee and min-edge grid without recomputing labels; 159 nowcast events: ROI +32.8% to +61.4% across the grid, baseline −50.3% to −86.3%. Still no historical L2 or real fills. `src/polyweather/models/economics.py`, `scripts/audit_settlement_alignment.py` |
| G2 (partial) | 2026-10-04→11-08, 159 nowcast events: RPS **0.1410** vs market **0.1455**; Brier 0.2023 vs 0.2604; log loss 0.4707 vs 0.4677; ECE **0.0205** vs market 0.0092; calibration slope **1.443** (outside 0.85–1.15). Baseline: RPS 0.7106 vs 0.3663, ECE 0.0187 vs 0.0159, slope 1.065. **G2 not approved:** nowcast ECE borders the limit and the slope fails; CRPS vs raw ensemble and forward L2 remain unmeasured. **Pure inference latency** (`scripts/benchmark_latency.py`, nowcast artifact, 2,000 iterations): p50 0.062 ms, p95 **0.093 ms**, p99 0.116 ms, pass <500 ms; it does not include DB/network/process, so it does not close the end-to-end criterion. The economic sweep is diagnostic, not edge. |
| L2 paper fills | `src/polyweather/models/economics.py:paper_fill_asks` walks the asks, charges the fee per level and returns shares/notional/average fill; `plan_buy_order` (`src/polyweather/execution/strategy.py`) is the only strategy→order path: it caps at `min(0.999, p_lcb)`, rounds to the tick, requires minimum depth, computes `expected_edge` and emits a candidate LIMIT IOC `OrderIntent`; the gate requires net edge ≥ `min_edge` before marking BUY or sending to live; `execute_paper` consumes that intent. `scripts/shadow_fills.py` joins a persisted `prediction_run` with the full saved book (`book_snapshots`) at `as_of`, requires freshness and `probability_lcb`, and evaluates with the shared plan (`logic_version=2`). By default it evaluates **only `highest`**; `lowest` requires `--statistics highest,lowest` and its current books are unreliable (asks 0.001 with high depth). It groups by `event_id` (fallback station/statistic/date) and keeps only the best `net_edge`; the rest become `DUPLICATE_EVENT`. `--persist` stores in `shadow_decisions` idempotently by `(run_id,prediction_id,config_hash)`; `scripts/settle_shadow.py` updates `outcome`, `settled_at` and `pnl` (BUY only) from `settlement_labels`, with CLI before METAR, and **only settles groups with exactly one winning bracket**; 0 or >1 winners are skipped. Synthetic smoke run 27/KLAX: books 0.06 and 0.08 → BUY 84-85°F and DUPLICATE_EVENT 86-87°F; `--persist` inserted 2 and the rerun 0; label 85°F settled the highest group with P&L 46.859 and the duplicate without P&L. A synthetic run with two overlapping brackets in the same event produced `invalid_groups=1`, `candidates=0`, without P&L. Forward smoke run 51 (05:33/14:28 UTC) evaluated 55 highest brackets, 2 `NO_EDGE`, 0 BUY. Test rows removed. It does not place orders; the scheduler is already deployed; more forward days and outcome calibration are missing |
| Preflight/risk | `src/polyweather/execution/risk.py` defines `RiskLimits`/`RiskState`/`RiskDecision`: absolute amounts per order, event, station/day and total, maximum open events, edge and minimum size; `evaluate_order` approves, reduces quantity or rejects and `apply_risk_decision` updates exposure. `scripts/preflight_orders.py` is a dry run: it uses the same `plan_buy_order` on a persisted run or `--live-books` (public CLOB book), sorts by edge, leaves one intent per event, reassigns `client_order_id` if it reduces size and emits JSON. Tick/min size come from the book/metadata of `market_snapshots`; if missing, the row is skipped (`missing_metadata`), never assumed 0.001. `--sizing kelly` (default) computes `f*=(p_lcb-c)/(1-c)` with `c=average fill+fee`, wager `B·λ·f*·m_t` and shares `wager/c`; `--sizing fixed` keeps the fixed cap. The probe estimates cost and replans to the final quantity; the risk gate keeps cutting. `--shadow-state` loads open shadow BUYs from other runs and the settled P&L: it applies real paper exposure, `--daily-loss-fraction` (default 2%) and `--max-drawdown-fraction` (default 10%), and excludes the current run to avoid double-counting its hypothetical fills. The cutoff is PIT: `run.as_of` with saved books, `now` with `--live-books`; an open position requires `book_observed_at <= cutoff` and `settled_at > cutoff`, and P&L only adds `settled_at <= cutoff`. It does not persist, sign or **send orders**; live execution is still pending. |
| Shadow cycle | `scripts/shadow_cycle.py` runs recent labels (`backfill_iem` + `backfill_labels`; a 3-day window ending on the last complete day per station, not on a partial label), `daily_refresh --build-only` to warm/verify artifacts, the collector **for every target in the horizon** (`--target-date --kind both`), `daily_refresh --force` after the books (it creates a new run at decision time; without `--force` an old run with later books would be reused), `shadow_fills --statistics highest --persist` for the latest ensemble run of each target/station in the horizon, and `settle_shadow`. `--dry-run` prints the pipeline without network/DB; `--skip-label-refresh`, `--skip-collect`, `--skip-settle` allow ablations. Smoke horizon=2 (targets 2026-11-10/11): runs 61/62 with fresh books; run 61 1 BUY, run 62 2 BUY and 1 `DUPLICATE_EVENT`; **not evidence of edge**. The CLI remains manual; the scheduler is already deployed as a systemd service, but uptime and forward validation are missing |
| Daily scheduler | `scripts/shadow_scheduler.py` waits for a UTC hour (default 12:00, after the US local day closes), takes a Postgres advisory lock (`pg_try_advisory_lock`) to prevent overlapping cycles, runs `shadow_cycle.py --horizon` as a subprocess and records `ok/error` in `data_health` with source `shadow_scheduler`; on startup it recovers a lost run if today's hour has already passed and there is no success recorded today (`--no-catch-up` disables it). Before running it skips if there is already a success for the date or, in scheduler mode, if any `prediction_runs.as_of` from today already exists; it marks the day as covered and `--force --once` overrides it. `--date` only applies with `--once`. It does not retry blindly because `shadow_cycle` creates new runs; a failure is marked `error` and the next daily cycle continues. |
| Nowcast scheduler | `scripts/nowcast_intraday.py` runs every 10 min and checks, per station, the local `[cutoff, cutoff+6 h)` window; it only persists if `as_of <= cutoff+15 min`. A late tick without an eligible run is rejected, records `data_health.nowcast_scheduler=degraded` and fails the cycle; if an eligible run already exists, the late tick is harmless. It selects the most recent registered nowcast artifact with `data_cutoff < target_date` and `cutoff_hour=15`, runs `predict_brackets --nowcast-artifact --station --as-of --persist` and then `shadow_fills --persist`; it is idempotent by `(station, target, model_version)`, uses the `polyweather-nowcast-intraday` advisory lock, keeps the `ok` heartbeat when no stations are due (critical threshold 26 h) **unless a previous `degraded`/`error` exists, which is preserved until a cycle with an eligible run**, and never sends orders. `--dry-run --as-of ...` prints the diagnosis without mutating. |
| Healthcheck | `scripts/healthcheck.py` reads `data_health` and evaluates real freshness (`now - last_ts`, not `lag_s`): CLOB 600 s (two collector cycles; the shadow fill requires 300 s separately), WSS 900 s, Gamma 1 h, METAR 2 h, forecasts 12 h, prices 24 h, METAR IEM 36 h, NWS CLI 36 h, labels 48 h, shadow/nowcast schedulers 26 h, `forward_audit` 2 h (optional), `forward_score` 26 h (optional until its first run), `challenger_weekly` 8 days and `drift_snapshot` 36 h (both optional until their first run); `error` is critical and `degraded` a warning. It exits 1 if there are criticals (or warnings with `--strict`), 2 if the DB or the webhook fails; `--json` and `--max-age SOURCE=SECONDS` for diagnosis. It does not contact venues. |
| Automatic collectors | `scripts/collector_loop.py` runs `collect.py` every 300 s, `collect_metar.py` every 600 s, `collect_forecasts.py` every 6 h and `collect_cli.py` every hour; a single sequential process, `polyweather-collector` advisory lock, timeouts and `--once`/`--dry-run`. `collect_cli.py` queries the official NWS CLI product via `api.weather.gov` **only for the 5 Polymarket US stations**, discards the preliminary afternoon reports (`VALID TODAY`/`TODAY`), accepts only the final report (`YESTERDAY`) and writes `nws_cli` labels with `input_source=nws_api:<product_id>` so that a later correction wins by `label_id` without colliding; it never relabels the global stations, which remain on METAR. The DSN travels in `DATABASE_URL` to the subprocess, never in argv or logs. It creates no predictions or orders. Evidence: `--once` collected 55 books, 129 METAR (71 new), 10 forecast runs and 5 CLI products with 10 official labels; the healthcheck went to 0 criticals. |
| Alerts | `healthcheck.py` sends to `ALERT_WEBHOOK_URL` a JSON with `text` (Slack) and `content` (Discord); it dedupes by `source:severity`, reminds every 900 s and sends one recovery notification. If reading Postgres fails it generates a synthetic critical alert `database:critical` before exiting 2. State in `.runtime/health_alert.json`; `--webhook-url`, `--alert-cooldown`, `--alert-state`, `--no-alert`. If the webhook fails with healthy health, it exits 2; if there are already criticals, it keeps 1. It does not contact venues. |
| Ensemble forecasts | Open-Meteo ensemble: 10 runs (5 stations × GFS/ECMWF), 29,520 hourly values; GFS 31 members, ECMWF 51; `run_time=NULL` (the endpoint does not expose the cycle), `fetched_at` (reception time) as conservative vintage; dedupe by content hash (an identical run inserts 0; a forecast update inserts a new run); `scripts/collect_forecasts.py` |
| Previous runs | 204,220 valid rows (5 stations × GFS/ECMWF/ICON × ~1,000 days × leads 1-7 × highest/lowest), 2024-01-19→2026-11-16; 77 future rows with a non-elapsed issue-date removed; aggregated to local maximum/minimum, the time of day is not stored; `scripts/backfill_previous.py` and `scripts/collect_previous.py` |
| Shadow report | `scripts/shadow_report.py` aggregates `shadow_decisions` per decision/station/date: BUY, `NO_EDGE`, `DUPLICATE_EVENT`, cost, fees, P&L, ROI only on settled BUY, win rate and average net edge; it separates unresolved BUY. Current smoke: 6 decisions target 2026-11-10 (1 BUY KMIA, 5 `NO_EDGE`), 0 settled. `--json`, `--start/--end`; it does not place orders. |
| Per-bracket prediction | Empirical residual baseline (bias + distribution by station/statistic/model/lead/month) emitted to live ladders: 10,260 GFS lead1 samples as of 2026-11-10, 130 groups; `scripts/predict_brackets.py`; by default it refits the baseline, and `--artifact` loads a registered JSON artifact; KLAX highest normalizes to 1 (the 3-decimal display can add up to 0.998) and uses the book mid only if it is <=900s (`--max-book-age-seconds`); an older book is persisted as `book_stale` without `edge`; the Gamma fallback has no timestamp and is persisted only as a price reference, without `edge`; Gamma prices with sum 2.56 in lowest are marked stale and generate no edge; `p_lcb` one-sided Wilson 95% and conservative `edge_lcb` per bracket (they are not a joint interval) |
| Inference persistence | `prediction_runs` + `bracket_predictions` (migrations 0008/0009/0011; 0011 requires a timestamp for `book`/`book_stale` in new rows and remains `NOT VALID` because of 8 legacy `book` rows without a timestamp, which the evaluator excludes); `scripts/predict_brackets.py --persist`; KLAX highest/lowest smoke target 2026-11-10: run_id=17, 22 rows, `data_cutoff=2026-11-09`, `model_version=residual-baseline-2026-11-09`, `artifact_sha256` in `features_hash` and `config`, probability sum 1.0 per ladder, 22 `features_hash`; 11 prices: 8 `book_stale` with timestamp and 0 edges, 3 `gamma` without timestamp and 0 edges, 11 without price; `max_book_age_seconds=900`; `as_of >=` all book timestamps; retry with the same `as_of` is idempotent; ensemble run 27 (KLAX target 2026-11-10, 22 rows) uses `model=ensemble`, 3 components in `config`, `features_hash` with `components`, and the same price rules; runs 28-32 cover target 2026-11-11 (110 rows) |
| Model registry | `model_versions` (migration 0010) + canonical JSON artifact with `artifact_sha256`; `scripts/build_baseline_artifact.py --model-version residual-baseline-2026-11-09 --end 2026-11-09` registered 10,260 samples, 130 groups and sha `e1c8006d8bac…`; inference with `--artifact` verifies version, model, lead, cutoff `< target` and sha against the registry; the artifact stays in `artifacts/models/` (gitignored); `scripts/build_ensemble_artifact.py` registers bundles with the same schema: a single SHA covers the JSON that references the component SHAs; `predict_brackets --champion` consumes the champion by `(family, lead)` and dispatches to the corresponding loader; `daily_refresh` uses the ensemble champion per lead and falls back to the fresh bundle if it does not exist; forward evaluations are persisted in `model_evaluations` (migration 0016) |
| Challenger | `scripts/challenger_report.py` scores each eligible `model_version` on settled labels, requires `model_versions.data_cutoff < target_date` (PIT, also as a Python safeguard) and uses only the most recent run per `(version, target, lead)` to avoid overrepresenting daily snapshots; if a label is missing or there is a unit mismatch in any bracket, it discards the whole ladder (it does not score surviving rows); it requires `--min-ladders` (default 30) and recommends promotion only if it improves the champion's Brier by `--min-improvement` (default 0.005). `--family` and `--lead` restrict the score and the champion to a replaceable route. The ranking uses Brier, then log loss, then version; `top-1` is reported but does not participate in the order. It adds counterfactual economics per version: it reproduces each settled bracket against the book saved at `run.as_of` (the same `plan_buy_order`/`execute_paper`), picks one trade per event and settles with the label; it measures the model, not only the orders the strategy came to place. `shadow_decisions` remains available as economics separate from the strategy/config. It applies `--min-settled` and `--min-net-pnl` before recommending, and persists economics and already-gated `promote` with `--persist`. It is read-only except for `--persist`: it does not change `model_versions.status`; `--persist` requires `--family` and `--lead` and adds snapshots to `model_evaluations`. Without forward labels it still returns `no_eligible_version`; pure tests of gates and ladder grouping |
| Drift | `scripts/drift_report.py` compares the daily residuals of `previous_daily_forecasts` against `settlement_labels` (°C→°F conversion), per station/model/lead/statistic, with a recent window (14 d) and a reference window (28 d). It requires a minimum sample and absolute MAE deterioration in addition to the ratio, so as not to react to noise; it also uses bias worsening (moving closer to zero does not count). Output: `ok` ×1, `warning` ×0.5, `drift` ×0 (suggested pause of that scope) and `insufficient` ×0 (configurable fail-closed); `src/polyweather/models/drift.py`. `preflight_orders.py --drift-json` consumes the report or `--drift-latest` takes the latest complete snapshot from Postgres with the same PIT/freshness rules: exact model for component runs and the minimum among the three members for `ensemble`, requiring full coverage; a missing or non-evaluable scope returns ×0 (fail-closed). Kelly composes the multiplier into the wager; fixed reduces `max_shares`. `--persist` saves the snapshot in `drift_reports`/`drift_scopes` with an idempotent hash (excluding `generated_at`); `polyweather-drift.timer` runs it daily, writes `artifacts/drift/latest.json` and updates `data_health.drift_snapshot` only if the report is complete and the artifact was written. The report includes `complete` and `filters`; `preflight_orders` rejects `complete=false` (for example `--only-degraded`, `--station`, `--model` or `--lead`), because missing scopes pause or falsify coverage. It also requires that `end` be strictly earlier than `run.as_of.date()` and that the age not exceed `--max-drift-age-days` (default 3). The timer generates the snapshot automatically; preflight remains an explicit dry run. Smoke 2026-09-01→11-09: 200 scopes (166 ok), 34 with warning/drift. |
| PIT labels | `settlement_labels.revision` (migration 0019) preserves corrections: `record_label` inserts a new revision when value/unit/bracket/counts change and remains idempotent if nothing changed. `load_residual_points(label_as_of=...)` chooses the revision in force by `computed_at <= as_of`. `training_samples`, `latest_label`, `challenger_report`, `evaluate_predictions` and `settle_shadow` select the latest revision before joining, avoiding duplicate samples. `training_samples(label_as_of=...)` allows training with the revision available at a PIT cutoff; `benchmark_closed.py --label-pit` applies the cutoff to the baseline and rebuilds the nowcast samples per event with those labels (METAR anchors are cached, without re-querying observations); `walk_forward.py`, `walk_forward_ensemble.py` and `walk_forward_nowcast.py` accept `--label-pit --label-settle-hour-utc 14`: each target re-queries its training samples with `end=target-1` and the latest revision with `computed_at <= target 14:00 UTC`, without accumulating future labels. In nowcast the METAR anchor is reused, but the training `observed_f` is the as-of label. **In `--label-pit` online calibration is disabled** (`calibration=disabled_pit`): calibration pairs do not propagate `computed_at` and, with backfilled labels, they would be hindsight; `raw_calibration_window`/`calibrated` remain without rows until that availability per label is implemented). This enables real vintages for forward PIT; it does not rebuild the historical backfilled labels. |
| Drift backtest | `scripts/drift_backtest.py` evaluates the signal with historical cuts. `--label-mode pit` (default) filters `settlement_labels.computed_at <= cutoff+1 14:00 UTC` and is only valid with labels captured live; `--label-mode retrospective` uses the most recent label and reproduces the 2026-08-01→11-02 smoke, but **it is not PIT**: in the current DB all historical labels have `computed_at=2026-11-10`, so the strict mode has no sample. Synthetic PIT smoke with labels computed the following day: 1 scope, current MAE 2.0 F, future 10.0 F, warning. It is not a promotion gate. |
| Promotion/rollback | `scripts/promote_model.py` is a dry run by default: it requires the challenger to recommend the version (`promote=true`, `best_version=<version>`, settled score and current champion evaluated), verifies that the artifact exists and its SHA matches `model_versions`, and shows the plan. The champion is scoped by `(model_family, config.lead_days)`; the partial index `0015_champion_scope.sql` prevents two champions on the same route. `--apply --confirm-version <version> --reason ...` removes the champion from that route, activates the target and inserts a row in `model_promotions` (migration 0014). In addition to the probabilistic gate, it requires counterfactual economics with `--min-settled` settled trades (default 30) and `--min-net-pnl` strictly exceeded (default 0). `--rollback` returns to the `previous_version` recorded by the last transition of the champion on that route; if there are several scopes, it requires `--family/--lead`. `predict_brackets --champion [--champion-family]` consumes the champion of the lead and `daily_refresh` uses it automatically for the ensemble family. |
| Forward evaluation | `scripts/evaluate_predictions.py` scores persisted `prediction_runs` against the latest `settlement_label` (prefers `nws_cli`, fallback `metar_routine`), requires unit and a complete ladder, and by default rejects snapshots after **15:00 local + 15 min** and uses **only the latest snapshot per `(model_version, target, lead, station)`** to avoid overrepresenting versions that ran many times (`--all-runs`/`--no-decision-cutoff` audit all; `--aggregate` summarizes per version and marks the lock role); it reports Brier/log loss/ECE/top-1 plus market Brier only with `book` quotes that also have a non-null `market_price_observed_at`; a `book` without a timestamp does not enter the comparison. `--json` emits a stable report (`status`, runs, aggregate and skipped) with `NaN` converted to `null`; `status=no_settled_predictions` distinguishes waiting for labels from a ladder failure. Synthetic smoke (run_id=21, KLAX highest 2026-11-09): 11 brackets, Brier 0.0040, market Brier 0.0090, skill +0.5556; data removed at the end. Registered forward sample: baseline run_id=17 (KLAX, target 2026-11-10, 22 rows) and 6 runs (20, 22-26; 5 stations, target 2026-11-11, 132 rows); ensemble run_id=27 (KLAX, target 2026-11-10, 22 rows) and 5 runs (28-32; 5 stations, target 2026-11-11, 110 rows); refresh run_id=33 and 34 (5 stations, targets 2026-11-10/11, 220 rows); 15 runs / 506 rows in total. The evaluator excludes by default runs without a registered `model_version`: the 4 legacy runs `residual-baseline-v0` (1, 6, 9, 12; 88 rows) are left out unless `--include-unregistered`; no run has fresh `book` quotes, so `market_n=0` and the model Brier can only be measured once settled labels exist. `--forward-only` requires `target_date >= 2026-11-10` and rejects evaluations earlier than the blind split. `scripts/forward_coverage.py` counts runs/predictions/pairs and forward archive (forecast/L2) **without selecting label values or computing holdout metrics**; it is the operational monitor to decide when the 2026-11-10 lock has enough sample. |
| Deterministic baseline | Temporal split 2024-01→2026-04-18 (train 8,200) vs 2026-04-18→11 (historical holdout 2,060 per model/lead1; already inspected, not a blind test); GFS MAE 2.57°F/Brier 0.774/coverage 0.967, ECMWF 2.78/0.742/0.958, ICON 2.13/0.760/0.967; Brier over a local ladder of 2°F bins, not the market; `scripts/train_baseline.py` |
| GFS walk-forward (own ladder) | Expansive lead1, 2025-01-01→2026-11-09: 6,780 total predictions (678 per station/statistic); residuals Brier 0.7769, log loss 1.8178, per-bracket binary ECE 0.0053, top-1 0.316, MAE 2.69→2.08 with bias; climatology Brier 1.0980, log loss 3.1513, ECE 0.0761, top-1 0.078; local synthetic ladder, not the market; `scripts/walk_forward.py` |
| ECMWF walk-forward (own ladder) | Same protocol and window; residuals Brier 0.7586, log loss 1.7752, ECE 0.0043, top-1 0.353, MAE 2.90→2.28 with bias; climatology Brier 1.0619, log loss 3.0158, ECE 0.0738, top-1 0.121 |
| GFS+ECMWF ensemble (common ladder) | Lead1, 2025-01-01→2026-11-09, 6,780 predictions: equal-weight average over a **common ladder centered on the mean of both forecasts**. Brier GFS 0.7764, ECMWF 0.7819, ensemble **0.7476**; log loss 1.8648/1.8680/1.6213; ECE 0.0057/0.0076/0.0181; top-1 0.317/0.311/0.364; climatology Brier 1.0970; no market or costs |
| GFS+ECMWF+ICON ensemble (common ladder) | 6,754 predictions with the intersection of the three models: Brier GFS 0.7773, ECMWF 0.7839, ICON 0.7688, ensemble **0.7371**; log loss 1.8611/1.8867/1.7993/1.5699; ECE 0.0058/0.0077/0.0044/0.0246; top-1 0.319/0.313/0.333/0.386; climatology 1.1012; `scripts/walk_forward_ensemble.py` |
| Calibrated 3-model ensemble (common ladder) | Online isotonic calibration, weekly refit and clipping: 6,704 predictions in the active window. Raw Brier 0.7370 → **0.7238**; log loss 1.5701 → **1.5629**; ECE 0.0246 → **0.0043**; top-1 0.387 → 0.387. It is the first calibration that improves Brier, but **it is not yet adopted in production**: 2025-01 is unstable with 500 pairs (0.8044 vs 0.7750) and the fixed-window warm-up comparison shows no material advantage for 5,000; market/costs are missing; 2026 is already included in the global metrics, so it is not a blind test; `scripts/walk_forward_ensemble.py` |
| Ensemble at inference | `--ensemble-artifact` loads a JSON bundle registered in `model_versions` with family `equal_weight_residual_ensemble`, verifies version, lead, `data_cutoff < target`, bundle SHA and, for each component, model + `model_version` + registered SHA; it requires the same `data_cutoff` in the three artifacts (not the same build wall-clock). It computes each ladder with its corrected baseline, averages probabilities with equal weights, normalizes and uses `p_lcb = min(p_lcb_components)` per bracket; `model=ensemble` in `prediction_runs`, components in `features_hash`, `config` and minimum `min_samples`. Smoke: run_id=27 (KLAX target 2026-11-10, 22 rows) and runs 28-32 (5 stations target 2026-11-11, 110 rows); 0 fresh `book` quotes; without settled labels. Isotonic calibration remains outside inference; there is no champion/promotion; `scripts/build_ensemble_artifact.py` and `scripts/predict_brackets.py` |
| Daily pipeline | `scripts/daily_refresh.py` takes the latest settled label (up to yesterday) as cutoff, builds/reuses GFS/ECMWF/ICON artifacts and ensemble bundles for leads 1..`--horizon` (default 2), verifies SHA/registry/cutoff/lead/min_samples of each artifact; `--build-only` stops after verification so that the cycle collects fresh books before the final pass, and persists one prediction per target/version/lead without duplicating runs (`prediction_run_exists`). `--min-samples` different from 60 adds the `-minN` suffix to the versions so as not to reuse artifacts with another threshold. `--shortlist` (which the pipeline passes to inference) limits to the 5 initial stations and avoids the ~94 global catalogs without data; runs 33/34 contain only those 5 stations. Real test: runs 33/34, 220 rows, cutoff 2026-11-09; a second execution only prints the two `skip existing prediction`; `--force` creates a new run at the current time and is what `shadow_cycle.py` uses; an old run evaluated with later books becomes stale (run 33 as_of 05:33, books 14:27). `shadow_fills` filters `statistics=highest` by default; `lowest` is opt-in and is not reliable with the current books. `--dry-run` available; the daily scheduler is documented separately and promotion remains human. If a registered champion exists for `(equal_weight_residual_ensemble, lead)`, inference uses `--champion --champion-family` and its version for the idempotent skip; without a champion it uses the fresh bundle. `--ignore-champion` forces the freshly built bundle. |
| Beta calibration (comparison) | Same common window 2025-03→2026-11 (n=6,164), weekly refit, 3 models: Brier **0.7190** vs isotonic 0.7189; log loss **1.5006** vs 1.5026; ECE 0.0069 vs **0.0037**; top-1 0.392 vs 0.393. No material Brier improvement and worse ECE; **not adopted**. In the full window beta starts later (n=6,514 vs 6,704) because the fit returns `None` during the unstable start; `scripts/walk_forward_ensemble.py --calibration beta` |
| Isotonic GFS calibration (own ladder) | Online, fit only with raw predictions from earlier dates and weekly refit: 6,730 predictions in the active window; Brier 0.7785 vs raw 0.7770, log loss 1.7295 vs 1.8191, ECE 0.0034 vs 0.0052, top-1 0.316 vs 0.315; **no Brier improvement** |
| Isotonic ECMWF calibration (own ladder) | Same protocol: 6,730 predictions; Brier 0.7588 vs raw 0.7584, log loss 1.6783 vs 1.7752, ECE 0.0032 vs 0.0042, top-1 0.363 vs 0.353; **no Brier improvement**, not adopted as a production layer; `scripts/walk_forward.py` |
| NautilusTrader | `2.0.0rc8` (pre-release, 2026-10-29); latest stable `1.231.0`; Python ≥3.13,<3.15 |

**Comparability:** the "own ladder" rows score each model with `local_ladder(forecast_f)`, so they are not comparable between models or with the "common ladder" rows. In the fair two-model ensemble comparison, ECMWF is worse than GFS (Brier 0.7819 vs 0.7764); ECMWF's lower Brier on its own ladder does not demonstrate superiority.

### Stability of the calibrated ensemble by lead

Common GFS+ECMWF+ICON ladder; active calibration window. Coverage varies by lead, so `n` is recorded per row. Raw Brier → calibrated Brier:

| Lead | n | Raw | Calibrated | Delta |
|---:|---:|---:|---:|---:|
| 1 | 6,704 | 0.7370 | **0.7238** | −0.0132 |
| 2 | 6,730 | 0.7603 | **0.7504** | −0.0099 |
| 3 | 6,704 | 0.7775 | **0.7700** | −0.0075 |
| 4 | 6,704 | 0.7933 | **0.7879** | −0.0054 |
| 5 | 6,704 | 0.8104 | **0.8072** | −0.0032 |
| 6 | 6,704 | 0.8253 | **0.8227** | −0.0026 |

On average calibration improves Brier up to lead 6, with decreasing gain and a different `n` at lead 2. These figures use the default of 500 pairs, which includes the unstable start of 2025-01; **they are not production validation**. Lead 7 is not evaluated with three models because ICON has no lead 7 samples in the history; GFS and ECMWF do, but a two-model ensemble would not be comparable with this table. In the common window 2025-03→2026-11, isotonic improves Brier in **10/10 station/statistic groups** (delta −0.0004 to −0.0300; the smallest is KDEN lowest); stability by regime and comparison against the market are missing.

### Monthly stability and calibration warm-up

With the default threshold `--calibration-min-pairs 500` and `--monthly`, the calibrator activates at ~5 days (500 pairs ≈ 50 events). In 2025-01 the calibrated Brier is 0.8044 vs raw 0.7750 and log loss 2.801 vs 1.686; the rest of the months (22/23) improve Brier. It is an unstable start and **it is not adopted**.

Warm-up sensitivity with a fixed evaluation window (lead 1, common ladder; calibration accumulates from 2025-01 and the metrics start in 2025-03 via `--eval-start`):

| Minimum pairs | n | Raw Brier | Calibrated Brier |
|---|---:|---:|---:|
| 500 | 3,060 | 0.7389 | 0.7214 |
| 2,000 | 3,060 | 0.7389 | 0.7214 |
| 5,000 | 3,060 | 0.7389 | 0.7213 |

The calibrated differences are ≤0.0001: in this fixed window the warm-up threshold does not change the result. The previous table was not comparable because each threshold had a different active window; January remains unstable with 500 pairs, but 5,000 does not materially improve March-December. The default remains 500. The fixed warm-up comparison does not use 2026; the 2026 history was already inspected in the global metrics and is not a blind test. A truly unseen test can only be forward from 2026-11-10.

**Forward holdout:** outcomes with settlement after 2026-11-09 are not in the current data and are reserved as a blind test; they will not be used to choose warm-up or calibrate, and no metrics will be reported until the model lock is fixed. **Pre-registered primary rule:** target ≥ 2026-11-10; snapshots with `as_of` ≤ **15:00 station local time + 15 min** are accepted; the nowcast scheduler checks a +6 h window but **does not persist** ticks after +15 min: without an eligible run it records `degraded` and fails; among the eligible ones it takes **one per `(model_version,target,lead,station)`**, the one with the highest `as_of` (tie-break by `run_id`); **primary model = nowcast@15**, with ensemble refresh and baseline as secondary/diagnostic, without selecting by outcome; `--all-runs` is audit only and does not produce the primary metric. **Operational lock:** `docs/FORWARD_LOCK.md` + `docs/forward-lock.json` (SHA `54355a47c6dc…`), verified by `evaluate_predictions --forward-lock`. **Pre-score audit:** `scripts/audit_forward_predictions.py` applies the same lock, local cutoff and per-snapshot dedupe as `evaluate_predictions`; it checks unique labels, probability sum within ±0.01 and coverage of the 5 stations **× highest/lowest** of the primary. Pass 2026-11-10→11: **54 eligible ladders, 0 invalid, 0 stations and 0 missing pairs** (11 redundant snapshots discarded). It is **fail-closed**: it walks the whole target range, and if a station has already passed its local cutoff without any eligible primary ladder —even if no row exists for that date— it ends with an error; `--now` allows simulating that instant.

**Open risks:** execution/paper order, real fee, redemption, WU→lowest bracket fallback (metadata only, not executed), historical coverage ≥200 resolutions, international, real forecast vintage and their quality. **Historical ensemble:** there are only forward snapshots from 2026-11-10 (30 runs, 51 members, 3 days); the nowcast with future members is blocked until the archive accumulates, it is not simulated in-sample. See `docs/ROADMAP.md` (Gate G0).

## Code

The implemented base lives in `src/polyweather/`:

- `domain/`: models, METAR parser, settlement, brackets, stations, slugs, event catalog and daily labels.
- `data/`: Gamma/CLOB clients, METAR client (AWC), IEM ASOS archive, official NWS CLI client/parser, historical previous-runs, and ensemble forecast client/parser (Open-Meteo).
- `models/`: empirical residual baseline corrected by bias, climatology, isotonic calibration, probability ensemble (average and conservative `p_lcb` combiner), reproducible JSON baseline artifacts and ensemble bundles, calibration metrics, one-sided Wilson intervals for `p_lcb`, evaluation helpers and scoring of persisted predictions.
- `storage/`: migrations and append-only Postgres store (`event_snapshots`, `market_snapshots`, `book_snapshots`, `quote_ticks`, `trade_ticks`, `metar_reports`, `price_history`, `forecast_runs`, `forecast_values`, `previous_daily_forecasts`, `settlement_labels`, `prediction_runs`, `bracket_predictions`, `model_versions`, `model_evaluations`, `data_health`).
- `scripts/`: smoke tests for discovery, Nautilus, WSS, forward WSS collector, settlement, PIT collectors, forecasts, official NWS CLI collector, IEM/labels/previous/prices backfill, baseline evaluation, walk-forward, multi-model ensemble, baseline/ensemble artifact build, orchestrated daily refresh, per-bracket prediction (baseline or ensemble), forward evaluation, challenger scorecard and gaps/liveness report.

Commands:

```bash
uv sync --extra dev
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
docker compose -f docker/compose.yaml up -d
.venv/bin/python scripts/collect.py
.venv/bin/python scripts/collect_metar.py
.venv/bin/python scripts/collect_forecasts.py
.venv/bin/python scripts/collect_previous.py
.venv/bin/python scripts/backfill_iem.py --start 2024-01-01 --end 2026-11-10
.venv/bin/python scripts/backfill_labels.py --start 2025-01-01
.venv/bin/python scripts/backfill_iem.py --recent-days 3
.venv/bin/python scripts/backfill_labels.py --recent-days 3
.venv/bin/python scripts/backfill_previous.py --start 2024-01-01
.venv/bin/python scripts/train_baseline.py --model gfs_seamless --lead 1
.venv/bin/python scripts/build_baseline_artifact.py --model-version residual-baseline-2026-11-09 --end 2026-11-09
.venv/bin/python scripts/build_ensemble_artifact.py --components artifacts/models/residual-baseline-2026-11-09.json artifacts/models/residual-ecmwf-2026-11-09.json artifacts/models/residual-icon-2026-11-09.json --model-version ensemble-equal-weight-2026-11-09
.venv/bin/python scripts/walk_forward.py --model gfs_seamless --lead 1
.venv/bin/python scripts/walk_forward.py --model gfs_seamless --lead 1 --label-pit --label-settle-hour-utc 14
.venv/bin/python scripts/walk_forward_ensemble.py --models gfs_seamless ecmwf_ifs025 icon_seamless --lead 1
.venv/bin/python scripts/predict_brackets.py --target 2026-11-10 --model gfs_seamless --station KLAX
.venv/bin/python scripts/predict_brackets.py --target 2026-11-10 --model gfs_seamless --station KLAX --artifact artifacts/models/residual-baseline-2026-11-09.json --persist
.venv/bin/python scripts/predict_brackets.py --target 2026-11-10 --station KLAX --ensemble-artifact artifacts/models/ensemble-equal-weight-2026-11-09.json --persist
.venv/bin/python scripts/predict_brackets.py --target 2026-11-10 --station KLAX --nowcast-artifact artifacts/models/nowcast-gfs-15h-2026-11-09.json --nowcast-sources aviationweather,iem_asos --as-of 2026-11-10T23:30:00Z
.venv/bin/python scripts/backfill_closed_events.py --start 2026-11-02 --end 2026-11-08 --cities los-angeles,houston,denver,seattle,miami --kinds highest --fidelity 15
.venv/bin/python scripts/benchmark_closed.py --start 2026-11-02 --end 2026-11-08 --cutoff-hour 6
.venv/bin/python scripts/benchmark_closed.py --start 2026-11-02 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --economic --max-price-age-min 30 --spread-cents 5 --price-lag-sec 900
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --kinds lowest --max-price-age-min 30 --price-lag-sec 900
.venv/bin/python scripts/benchmark_latency.py
.venv/bin/python scripts/benchmark_latency.py --json
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --economic-sweep --max-price-age-min 30 --price-lag-sec 900 --sweep-spread-cents 2,5,10 --sweep-fee-rates 0.05 --sweep-min-edges 0.02,0.05,0.10
.venv/bin/python scripts/audit_settlement_alignment.py --start 2026-10-04 --end 2026-11-08 --kinds highest
.venv/bin/python scripts/shadow_fills.py --run-id 27 --max-book-age-seconds 300 --statistics highest --persist
.venv/bin/python scripts/settle_shadow.py --start 2026-11-10 --end 2026-11-10
.venv/bin/python scripts/shadow_report.py
.venv/bin/python scripts/shadow_report.py --json
.venv/bin/python scripts/shadow_cycle.py --date 2026-11-10 --horizon 2 --dry-run
.venv/bin/python scripts/shadow_cycle.py --date 2026-11-10 --horizon 2
.venv/bin/python scripts/shadow_scheduler.py --once --dry-run
.venv/bin/python scripts/shadow_scheduler.py --once
.venv/bin/python scripts/shadow_scheduler.py --at 12:00
.venv/bin/python scripts/nowcast_intraday.py --dry-run --as-of 2026-11-10T20:05:00Z
.venv/bin/python scripts/nowcast_intraday.py --once
.venv/bin/python scripts/healthcheck.py
.venv/bin/python scripts/healthcheck.py --json
.venv/bin/python scripts/healthcheck.py --strict
ALERT_WEBHOOK_URL=https://hooks.slack.com/services/... .venv/bin/python scripts/healthcheck.py
.venv/bin/python scripts/healthcheck.py --webhook-url https://discord.com/api/webhooks/...
.venv/bin/python scripts/healthcheck.py --no-alert --json
.venv/bin/python scripts/collector_loop.py --dry-run
.venv/bin/python scripts/collector_loop.py --once
.venv/bin/python scripts/collector_loop.py
.venv/bin/python scripts/collect_cli.py --dry-run
.venv/bin/python scripts/collect_cli.py
.venv/bin/python scripts/daily_refresh.py --build-only
.venv/bin/python scripts/daily_refresh.py --dry-run
.venv/bin/python scripts/daily_refresh.py --force
.venv/bin/python scripts/daily_refresh.py --force --ignore-champion
.venv/bin/python scripts/build_forward_lock.py
.venv/bin/python scripts/evaluate_predictions.py --start 2026-11-10 --forward-only --forward-lock docs/forward-lock.json --aggregate
.venv/bin/python scripts/evaluate_predictions.py --start 2026-11-10 --forward-only --forward-lock docs/forward-lock.json --aggregate --json
.venv/bin/python scripts/evaluate_predictions.py --start 2026-11-10 --forward-only --no-decision-cutoff --all-runs
.venv/bin/python scripts/forward_coverage.py --end 2026-11-12
.venv/bin/python scripts/forward_coverage.py --end 2026-11-12 --json
.venv/bin/python scripts/audit_forward_predictions.py
.venv/bin/python scripts/audit_forward_predictions.py --record-health
.venv/bin/python scripts/audit_forward_predictions.py --json
.venv/bin/python scripts/predict_brackets.py --champion --champion-family equal_weight_residual_ensemble --target 2026-11-10 --lead 1
.venv/bin/python scripts/drift_report.py --start 2026-09-01 --end 2026-11-09 --json --json-out artifacts/drift.json
.venv/bin/python scripts/drift_backtest.py --start 2026-08-01 --end 2026-11-02 --horizon 7 --label-mode retrospective
.venv/bin/python scripts/preflight_orders.py --run-id <run_id> --drift-json artifacts/drift.json
.venv/bin/python scripts/preflight_orders.py --run-id <run_id> --drift-latest
.venv/bin/python scripts/promote_model.py --version <model_version>
.venv/bin/python scripts/promote_model.py --version <model_version> --apply --confirm-version <model_version> --reason "..."
.venv/bin/python scripts/promote_model.py --rollback --family <family> --lead <lead>
.venv/bin/python scripts/promote_model.py --rollback --family <family> --lead <lead> --apply --confirm-version <previous_version> --reason "..."
.venv/bin/python scripts/backfill_prices.py
.venv/bin/python scripts/smoke_polymarket.py
.venv/bin/python scripts/smoke_nautilus.py
.venv/bin/python scripts/backtest_nautilus.py --token-id TEST --market-id m \
  --quote 1700000000000000000,0.49,0.50,100,100 --quantity 10 --limit 0.50 --settlement yes
.venv/bin/python scripts/replay_quotes_nautilus.py --token-id TOKEN --market-id MARKET \
  --start 2026-11-10T17:00:00Z --end 2026-11-10T18:00:00Z --quantity 10 --limit 0.68
.venv/bin/python scripts/replay_l2_nautilus.py --token-id TOKEN --market-id MARKET \
  --start 2026-11-10T14:45:00Z --end 2026-11-10T15:00:00Z \
  --entry-at 2026-11-10T14:51:35Z --quantity 100 --limit 0.999 --compare-shadow
.venv/bin/python scripts/benchmark_closed.py --start 2026-11-02 --end 2026-11-08 \
  --cutoff-hour 6 --nowcast-cutoff 15 --economic --max-price-age-min 30 \
  --spread-cents 5 --price-lag-sec 900 --nautilus
.venv/bin/python scripts/reconcile_shadow_l2.py --all
.venv/bin/python scripts/data_gap_report.py --hours 2 --warmup-minutes 10
.venv/bin/python scripts/smoke_wss.py --seconds 20
.venv/bin/python scripts/collect_wss.py --seconds 30
.venv/bin/python scripts/collect_wss.py
.venv/bin/python scripts/volume_report.py --days 30
.venv/bin/python scripts/spread_report.py
.venv/bin/python scripts/market_metadata.py
.venv/bin/python scripts/sweep_settlements.py --days 8
.venv/bin/python scripts/smoke_settlement.py \
  highest-temperature-in-los-angeles-on-november-8-2026 \
  --icao KLAX --timezone America/Los_Angeles --unit F --kind highest
```

The local DB listens on `127.0.0.1:5433` (`polyweather/polyweather`); `scripts/collect.py` uses `DATABASE_URL` or that DSN by default. The storage integration tests only run if `TEST_DATABASE_URL` is defined; without it they are skipped.

### Deployment with systemd (user)

Units in `deploy/systemd/`: `polyweather.target` groups the complete paper/shadow automation; `polyweather-db.service` (Postgres at boot), `polyweather-collector.service`, `polyweather-wss.service`, `polyweather-shadow-scheduler.service`, `polyweather-nowcast.timer` (every 10 min), `polyweather-forward-audit.timer` (every 15 min), `polyweather-labels.timer` (06:15, 07:15, 08:15, 08:45, 09:15, 09:45 and 13:10 UTC; IEM + labels; early runs are provisional, and 09:15/09:45 are IEM-lag retries), `polyweather-forward-score.timer` (09:00, 09:30, 10:00, 13:40 and 14:40 UTC; each run refreshes AWC first, so 09:00 can use the ~08:53 post-close report; 09:30/10:00 retry IEM/labels; persists `artifacts/forward/latest.json` + `data_health.forward_score`), `polyweather-prices.timer` (09:20 and 21:20 UTC; refreshes `price_history`), `polyweather-challenger.timer` (weekly, Monday 16:00 UTC), `polyweather-drift.timer` (daily, 14:00 UTC; persists snapshot, writes `artifacts/drift/latest.json` and updates `data_health.drift_snapshot`, warning after 36 h) and `polyweather-health.timer` (every 5 min). The weekly job runs 4 h after the 12:00 UTC daily refresh so as not to score stale labels; its healthcheck is optional until the first run so as not to alert on a clean deploy. The installer replaces `@PROJECT_DIR@` with the real checkout and writes to `~/.config/systemd/user`:

```bash
cp .env.example .env   # fill in DATABASE_URL and ALERT_WEBHOOK_URL; .env is not versioned
./deploy/install-systemd.sh
systemctl --user daemon-reload
systemctl --user enable polyweather.target
systemctl --user restart polyweather.target
systemctl --user status polyweather.target
systemctl --user list-timers 'polyweather-*' --all
journalctl --user -u polyweather-wss.service -n 50
journalctl --user -u polyweather-challenger.service -n 50
journalctl --user -u polyweather-health.service -n 50
```

`make status` prints the target state, active timers and the freshness report; `make stop` and `make restart` apply to all units through `PartOf=polyweather.target`; `make verify-units` renders the units to a temporary XDG root and runs `systemd-analyze --user verify` without enabling anything. The target automates collection, forecasts, labels, daily model refresh/shadow fills, settlement, forward scoring/audit, drift, challenger evaluation and health alerts. Champion promotion/rollback and any live execution remain explicit, human-gated commands; they are not enabled by the target.

`deploy/install-systemd.sh --enable` installs the units, disables legacy per-unit boot symlinks, enables the target and restarts it so changed unit files apply; it tries `loginctl enable-linger "$USER"` so it survives logout/reboot. With no webhook configured the healthcheck sends nothing; with a webhook, repeated alerts are grouped for 900 s and recovery is notified once. The target runs paper/shadow only; there are no live orders.

## Documents

- [Master plan](docs/PLAN.md): decisions, model, self-learning, risk, execution and success criteria.
- [Research](docs/RESEARCH.md): primary sources, APIs, settlement rules, evidence of market efficiency.
- [Architecture](docs/ARCHITECTURE.md): diagrams, components, data contracts, Nautilus integration, deployment.
- [Model Card](docs/MODEL_CARD.md): assumptions, features, G2 metrics, limits and change rules of the primary model.
- [Roadmap](docs/ROADMAP.md): phases, tasks and acceptance gates.
- [Forward lock](docs/FORWARD_LOCK.md): versions, SHAs and the pre-registered holdout rule.
- [Releasing](docs/RELEASING.md): version policy, tags, changelog and GitHub Releases.
- [Stations](docs/STATIONS.md): city map, ICAO, timezone, unit, bracket and settlement traps.

## Recommended initial scope

- **Venue**: Polymarket.com (global). Polymarket US is left for a later phase.
- **Market**: only "highest temperature" in v1; `lowest` is integrated in phase 2-3 (the parser already supports it).
- **Stations**: KLAX, KHOU, KDEN, KSEA, KMIA (US shortlist; 5/5 pass ≥$10k/day over 30d; NYC/Atlanta/London/HK compared).
- **Model**: EMOS/ensemble + per-station bias + intraday nowcast + calibration + blend with the market.
- **Execution**: maker-first; taker only if net edge exceeds fees, spread and slippage with a lower confidence bound.
- **Risk**: fractional Kelly, caps per event/station/region/day, kill switch.
- **Validation**: walk-forward, shadow trading and small capital before scaling.

## Principles

- Point-in-time: no feature may use data later than the decision instant.
- The same `SettlementSpec` is used for backtest and production.
- The model is promoted on statistical and economic evidence, not on an isolated metric.
- Every trade is tied to `model_version`, `prediction_id` and data snapshot.
- If there is no edge after costs, the system does not trade. No trades is a valid outcome.
