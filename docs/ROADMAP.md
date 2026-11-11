# Roadmap — PolyWeather

> Build order. Each phase ends in a measurable **gate**. Do not proceed if the gate fails; iterate or pivot. Time ranges are indicative, not commitments.

## 0. Initial Scope (v1)

| Dimension | Decision |
|---|---|
| Venue | Polymarket.com (global) |
| Market | Only "highest temperature" in v1; `lowest` is integrated in phase 2-3 (the parser already supports it) |
| Stations | KLAX, KHOU, KDEN, KSEA, KMIA |
| Unit | °F (US contracts) |
| Settlement | Routine METAR; exact parser; `statistic` highest/lowest |
| Model | Ensemble + EMOS + bias + nowcast + calibration + blend |
| Execution | Maker-first; selective taker |
| Capital | Paper/shadow; then small live |
| Nautilus | `2.0.0rc8` pinned |

**Why these 5:** initial shortlist for diverse regimes (marine, gulf, front/elevation, marine, subtropical) and available US data (NBM/HRRR/GFS/ECMWF). The 30-day validation (`scripts/volume_report.py`) gives 5/5 ≥$10k/day: LA ~$39.0k, Houston ~$35.8k, Denver ~$30.5k, Seattle ~$30.1k, Miami ~$45.2k. Over 30 days NYC (~$57.5k) and Atlanta (~$35.3k) have more volume and remain rotation candidates; the shortlist is not "top-5 by volume", but a diversified base that passes the threshold. They are **not** the highest global volume ones: London (~$61.2k) and Hong Kong (~$92.0k) lead, but the international backfill is not solved.

**Why not international in v1:** more stations, °C units, fewer local models, special HKO and greater data complexity. It is added after testing the pipeline.

## Current Status (2026-11-10)

| Phase | Status | Gate | What is missing |
|---|---|---|---|
| **0 — Spikes** | Almost closed; not signed off | **G0 open** | Real fee with fill/paper, redemption, multi-day spread, historical sweep ≥200 resolutions |
| **1 — Data platform** | In progress | **G1 open** | Historical events, prices >7 d, data quality/leakage, Redis/lake; WSS quotes/trades already forward, L2 gaps still need measuring; IEM and labels already covered |
| **2 — Model v1** | In progress: baseline, nowcast, ensemble and market benchmark | G2 | On 161 highest events with aligned settlement (19 Denver KBKF excluded) the baseline loses against the market; the nowcast has no robust edge: at 15:00 it wins Brier/top-1 but loses log loss, and at 18:00 the market wins Brier/log loss. **It is not economic edge** because it uses normalized last-trade prices, without fees/spread/fills or forward validation; stations/regimes and an executable backtest are missing |
| **3 — Backtest/strategy** | In progress: paper fills/settlement v0, manual shadow cycle, Nautilus fill/settlement harness and replay of real L1 quotes; multi-event backtest, L2/latency and strategy missing | G3 | Depends on the model and the fill/fee model; the current signal has no executable economic edge |
| **4 — Shadow** | Partial: manual pipeline labels→collector→refresh→fills→settle, daily scheduler, healthcheck with webhook alerts and collector loop deployed on systemd | G4 | Missing uptime, runbooks, fill-vs-reality comparison and ≥2 weeks of forward |
| **5 — Small live** | Not started | G5 | Requires credentials, wallet and explicit authorization |
| **6 — Auto-learning** | Not started | G6 | Only after operating stably |

**Data available at the cut-off:** 188 active/future events and 214 closed (2,068 active brackets + 2,354 closed), 147,233 METAR (2024-01-01→2026-11-09), 10,440 daily labels, 204,220 valid previous-run forecasts (3 models, leads 1-7, 2024-01-19→2026-11-16; 77 rows with a future issue-date discarded), 825,252 price points (194,086 active + 631,166 closed), 29,520 ensemble forecast values and 69 UMA resolutions from the aligned subset (2-8 Nov; not KBKF). They are enough to build the pipeline and the closed benchmark, **not** to conclude that there is edge: 19 Denver events 2026-10-04→22 resolved in KBKF and are not aligned with the KDEN registry/nowcast; coverage of historical events/prices is missing, as are ensemble forecast vintage and forward validation; lowest ladders are stale (YES sum 1.3–3.0).

**Freshness not demonstrated:** `data_health.lag_s` is the lag computed at write time; it is not current freshness. Collectors are manual and `status='ok'` does not prove the G1 SLO. Real age is computed with `now() - last_ts`; at the cut-off, METAR already exceeds 60 minutes. Phase 1 remains **partial** and G1 **is not met**.

**Next work without waiting:** forward validation from 2026-11-10; monitor coverage with `scripts/forward_coverage.py` (counts runs/predictions/pairs/labels and forecast/L2 archive, without reading holdout values or metrics) and audit ladders with `scripts/audit_forward_predictions.py` (same eligibility as the scorer: lock/cutoff/last snapshot, unique labels, sum ±0.01, fail-closed primary coverage per station); extend the highest backfill to more stations/regimes, including station KBKF for the early Denver stretch, and lowest with executable quotes; accumulate ensemble/L2 forward (the collector already archives books every 5 min and forecast every 6 h). **Blocked by data:** nowcast with future members (no historical ensemble 2024–2026), multi-day spread, real/paper/redemption fee (account/credentials), ensemble vintage (>3 days of retention) and live validation.

## 1. Phases

```mermaid
flowchart LR
  P0[Phase 0: Spikes] --> P1[Phase 1: Data]
  P1 --> P2[Phase 2: Model]
  P2 --> P3[Phase 3: Backtest]
  P3 -->|Gate G3 passes| P4[Phase 4: Shadow]
  P3 -->|Gate G3 fails| X[No-go / pivot]
  P4 --> P5[Phase 5: Small live]
  P5 --> P6[Phase 6: Auto-learning + expansion]
```

## Phase 0 — Foundations and Spikes

**Objective:** eliminate technical unknowns before writing the system.

### Tasks

- [x] Repo scaffold: `pyproject.toml`, `uv`, Python 3.12, lint/format/test.
- [x] Install `nautilus_trader==2.0.0rc8` in an isolated venv; verify wheels/Rust.
- [x] Smoke test: discover an active weather event, load the `BinaryOption`, subscribe to the book, receive quotes/trades. Validated by `scripts/smoke_wss.py`: `QuoteTick`, managed book 19 bids/29 asks and `update_count` 49→51 in 20 s; no trades in the window.
- [x] Validate the shortlist with **30-day** volume, not just 24 h; `scripts/volume_report.py`: 5/5 ≥$10k/day (LA ~$39.0k, HOU ~$35.8k, DEN ~$30.5k, SEA ~$30.1k, MIA ~$45.2k).
- [ ] Measure median spread and depth of the shortlist on a multi-day sample; volume does not prove executability. **Partial:** `scripts/spread_report.py` (snapshot 2026-11-10) gives 5/5 ≤5¢ median (LA 1.70¢, HOU 1.95¢, DEN 0.60¢, SEA 0.60¢, MIA 1.30¢); it still needs repeating over several days.
- [x] Implement discovery guard: require `version == "v1"` for weather; if v2/unknown appears, halt and review (no silent fallback).
- [x] Verify metadata: `scripts/market_metadata.py` → 188 events/2,068 markets, 0 anomalies; 100% v1, min 5, tick 0.001/0.01, negRisk, feesEnabled and acceptingOrders. Real fee with a fill is still pending.
- [ ] Confirm real fee and min size with a paper fill/order; `takerBaseFee=1000` is not enough to validate the formula. **Partial:** native `PolymarketFeeModel` validated offline with a taker order and Gamma fee schedule (`tests/test_nautilus_fee.py`): matches `0.05·C·p·(1-p)` in pUSD; real fill/reconciliation still missing.
- [ ] Test paper order or data tester; verify how it reports resolution and redemption (`PolymarketPositionClient`/Deposit Wallet; not automatic).
- [x] Implement `SettlementSpec` + METAR parser (T group, body, `M`, rounding half-up, local day, `statistic`).
- [x] Implement °F/°C brackets and normalization; edge-case tests.
- [x] Register 51 city slugs (50 METAR + HKO) + Polymarket US (see `STATIONS.md`).
- [x] WSS market channel validated with the native data client (`scripts/smoke_wss.py`).
- [ ] Test remaining APIs: IEM, Open-Meteo, HKO; Gamma/CLOB/AWC already used live.
- [ ] Validate parser against available resolutions; **partially done:** 69/69 UMA resolutions confirmed in the aligned US subset (2-8 Nov), 0 mismatches, and **161/161** highest winners of the benchmark (2026-10-04→11-08) contain the METAR label value (`scripts/audit_settlement_alignment.py`); **does not cover** the 19 Denver KBKF; historical sweep ≥200 and non-US missing. Reproducible with `scripts/sweep_settlements.py`.
- [x] Document decisions: native adapter vs fallback; 5 stations; version.

### Gate G0

| Criterion | Threshold |
|---|---|
| Active markets parsed | 100% |
| Valid brackets (no unexplained gaps) | ≥99% |
| Parser vs historical resolutions | ≥99.9% of the total available; 0 unexplained mismatches |
| Instrument loaded in Nautilus | Yes, without errors |
| WSS book | Snapshot + deltas OK |
| Fees/min size/tick | Confirmed |
| Version/fallback decision | Documented |
| No schema blocker | Yes |

**Status 2026-11-10:** catalog 188 events/2,068 brackets, 0 ladder errors; metadata 2,068/2,068 consistent (v1, min 5, tick 0.001/0.01, negRisk, fees flags, accepting); `PolymarketDataLoader` loaded a `BinaryOption`; parser 69/69 on UMA resolutions of the aligned subset (2-8 Nov; not KBKF); CLOB `/book` OK; WSS market channel validated; shortlist 5/5 ≥$10k/day over 30d. Native fee validated offline; real fees with fill, paper order and redemption remain open.

**If it fails:** do not proceed. Fix the parser or the adapter; if the RC adapter does not load weather, evaluate `1.231.0` or a thin exec client with `polymarket-client` (but the backtest stays on Nautilus).

## Phase 1 — Data Platform

**Objective:** a point-in-time, reproducible database with measurable coverage and freshness.

**Status 2026-11-10 (partial):** local Postgres 16 with migrations; Gamma collector for active/future events, `/book` collector for the shortlist, live METAR collector, CLOB price backfill and ensemble forecast collector. First snapshot: 188 events/2,068 markets; the book accumulates 110 rows (55 tokens × two cut-offs). A refetch with changed liquidity, volume, prices and `updatedAt` kept 188/2,068 because the hash uses a stable projection. METAR: 124 reports/24 h across 5 stations, second run 0 inserts. Prices: 110 tokens/194,086 points, second run 0 inserts. Forecasts: 10 runs/29,520 values (GFS 31, ECMWF 51), second run 0 inserts; `run_time=NULL` because the endpoint does not expose it. Redis, lake, historical forecast vintage, event/Data API backfills, data quality and dashboard remain pending.

### Tasks

- [x] Postgres schema + migrations (`0001_core.sql`; Timescale deferred).
- [ ] Redis Streams + cache; collector locks.
- [ ] Partitioned Parquet lake.
- [x] Gamma collector: active/future events, metadata, rules and brackets.
- [x] Gamma collector: closed events and historical slug backfill. **Partial:** 214 events (180 highest from 2026-10-04→11-08 + 34 lowest from 2026-11-02→08), 2,354 markets and 631,166 price points at 15 min; `scripts/backfill_closed_events.py`; still needs extending to more stations and ≥2025. Lowest ladders are stale and stay out of the benchmark.
- [x] CLOB collector: `/book` REST books for the shortlist, persisted as PIT snapshots.
- [x] CLOB WSS forward collector: native data client, 20 events / 220 tokens (current + next per city/kind), quotes and trades in append-only tables; discovery by each city's local date and writer with retry; initial smoke 45 s with 854 quotes and health `wss=ok`; `scripts/collect_wss.py` and `polyweather-wss.service`. **Partial:** 0 trades in the window and p95 measurement of L2 gaps still pending.
- [x] Feed gap/event-age/liveness report: `scripts/data_gap_report.py --start 2026-11-10T17:38:09Z --end 2026-11-10T18:38:09Z --warmup-minutes 20` (cut `received_at`/`created_at <= end`; counts only change with backfill) over 44,082 valid quotes (98 tokens): event gaps p95 0.370 s, p99 0.820 s, max 14.283 s; **global reception gaps** p50 0.025 s, p95 0.359 s, p99 0.791 s, max 31.411 s, 2 >5 s and 0 >120 s (there was no 12 min stall); event age p50 0.012 s, p95 0.043 s, p99 0.144 s, max 725.236 s; 10,358 quotes without depth and **611 extra rows with the same `(token_id, observed_at)`**. REST books: 660 valid, 328 one-sided; event gaps p95 0.074 s, p99 309.391 s; **insert/polling** (`insert_gap_kind=rest_polling_5min`) p50 312.764 s due to the 5 min REST cycle (not WSS liveness); age p50 1.280 s, p95 2.683 s; 0 duplicate timestamps. Event gaps measure market activity; reception gaps measure collector continuity. Event age **is not pure latency**: the 725 s maximum is a row with an old timestamp and a different state. **Partial:** 24 h window missing, distinguish snapshot from delta and exclude illiquid tokens.
- [x] Live METAR collector: aviationweather JSON; revisions, `report_type` and `is_correction` persisted.
- [x] IEM and labels backfill: 147,233 METAR reports (type 3 routine / type 4 SPECI) and 10,440 daily labels 2024-01-01→2026-11-09; 69/69 UMA resolutions of the aligned subset (2-8 Nov; not KBKF) and 161/161 highest benchmark winners contain the label value; `scripts/backfill_iem.py` and `scripts/backfill_labels.py`.
- [x] Live forecasts collector: Open-Meteo ensemble GFS/ECMWF; 10 runs/29,520 values; dedupe by `content_hash`. **Partial:** `run_time` is not available; vintage backfill and NBM/HRRR evaluation missing.
- [x] Forecast backfill: deterministic Previous Runs, 204,220 valid rows (GFS/ECMWF/ICON, leads 1-7, 2024-01-19→2026-11-16); `run_time` not available, `fetched_at` used as a conservative bound; 77 rows with a future issue-date discarded.
- [x] Official NWS CLI collector (Polymarket US): `scripts/collect_cli.py` queries `api.weather.gov` for KNYC/KMDW/KSFO/KMIA/KLAX, parses local date and high/low in °F, **discards `TODAY` preliminaries** and persists only `YESTERDAY` finals as `nws_cli` labels (`cli-v1`, `input_source=nws_api:<product_id>`); it never relabels global stations. 5 products/10 labels from 2026-11-09. `nws_cli` health 36 h; integrated into the collector loop every 6 h.
- [ ] HKO collector (even if v1 does not use it; prepare it).
- [x] CLOB `/prices-history` backfill for the shortlist: 110 tokens/194,086 points, window ≤7 d at 1 min; plus 2,354 closed tokens/631,166 points at 15 min; idempotent. Lowest stale (YES sum 1.3–3.0), not benchmarkable.
- [ ] Data API backfill: trades/activity and granularity verification.
- [ ] Event backfill from Jan-2025; handle slug changes (early ones like `jan-22` vs current) and low density in 2024/early 2025.
- [ ] Data quality: freshness, gaps, duplicates, revision, timezone/DST.
- [ ] Leakage tests: no feature with a future timestamp.
- [ ] Base dashboard: coverage, lag, gaps.

### Gate G1

| Criterion | Threshold |
|---|---|
| Active markets tracked | 100% |
| Live book gap | p95 < 5 s; maximum < 2 min |
| METAR freshness | p95 < 60 min |
| Price backfill | Documented coverage; no gaps > 1 day in the test period |
| Labels vs resolutions | ≥99% |
| Leakage tests | 100% pass |
| Deterministic replay | Same input → same output |
| Cost/rate limits | Within limits |

**If it fails:** reduce scope (fewer stations) before proceeding; do not train on incomplete data.

## Phase 2 — Model v1

**Objective:** a calibrated distribution of the settlement, with an honest benchmark.

### Tasks

- [ ] Baselines: persistence and NBM; raw ensemble already implemented.
- [x] Empirical climatology per station/statistic/month with pooled fallback; `scripts/walk_forward.py` evaluates it as a baseline.
- [x] Empirical residual baseline corrected by bias, monthly/pooled fallback and per-bracket probabilities over live ladders; `scripts/train_baseline.py` and `scripts/predict_brackets.py`.
- [ ] EMOS per station/lead; Student-t; bias state.
- [x] Equal-weight ensemble of GFS+ECMWF+ICON probabilities over the common ladder; walk-forward lead1 2025-01-01→2026-11-09: 6,754 predictions, ensemble Brier 0.7371 vs GFS 0.7773 / ECMWF 0.7839 / ICON 0.7688; `scripts/walk_forward_ensemble.py`.
- [x] Ensemble at inference with gate: 3 artifacts with the same `data_cutoff` (not the same build wall-clock), bundle registered with SHA and verified components; `p_lcb = min(p_lcb_componentes)` per bracket; `model=ensemble` and components in `features_hash`/`config`; runs 27 (KLAX target 2026-11-10) and 28-32 (5 stations target 2026-11-11); 0 fresh `book` quotes and no settled labels. `scripts/build_ensemble_artifact.py`, `scripts/predict_brackets.py --ensemble-artifact`, promotion/rollback in `scripts/promote_model.py` and `predict_brackets.py --champion`; the daily pipeline uses the ensemble champion per lead; forward comparison missing.
- [x] Daily pipeline `scripts/daily_refresh.py`: cutoff = last settled label, builds/reuses baseline + ensemble artifacts per lead, verifies registry/SHA/cutoff/lead/min_samples, non-default `--min-samples` versions with a `-minN` suffix, `--shortlist` of 5 stations, `prediction_run_exists` to avoid duplication; `--force` creates a fresh run for the shadow cycle. Runs 33/34 persisted and second execution skip-only. Scheduler, retries/alerts and promotion missing.
- [ ] Intraday nowcast (observed maximum + future members). **Blocked by historical coverage:** `forecast_runs` only has forward ensemble from 2026-11-10 (30 runs, 5 stations, 2 models, 51 members, 3 days of validity); no 2024–2026 archive exists for walk-forward. No other in-sample variant is implemented; the collector already archives a snapshot every 6 h and it must accumulate before evaluating.
  - [x] METAR point-in-time nowcast v0: reconstructs the extreme with reports `observed_at_utc < cutoff` local; anchors `highest` = max(observed, forecast) before 15:00 and observed after, `lowest` = observed. MAE with GFS lead1 (5 stations, 10,260 samples): highest 2.297°F forecast → 1.777 at 12:00 → 0.467 at 15:00 → 0.019 at 18:00; lowest 2.997°F → 0.583 at 12:00 → 0.474 at 18:00. `src/polyweather/models/nowcast.py` and `scripts/walk_forward_nowcast.py --skip-brackets`.
  - [x] Nowcast bracket walk-forward (train up to t-1, evaluation 2025-03-01→2026-11-09, local ladder centered on the forecast): 15:00 cutoff Brier 0.2515 vs 0.7731 for the forecast, top-1 0.841 vs 0.319 (n=6,190); 18:00 cutoff Brier 0.1059 vs 0.7731, top-1 0.942 vs 0.319 (n=6,190). The 15:00 cut was chosen by looking at the same history (in-sample selection); the observation timestamp is used as an availability proxy, there is no publication vintage, and it was not compared against market price.
  - [x] Nowcast artifact `metar_nowcast_empirical_residual` + registry: `scripts/build_nowcast_artifact.py --cutoff-hour 15 --end 2026-11-09` produced 10,260 samples, 130 groups, `data_cutoff=2026-11-09`, sha `658ab1f4be7d…`; `predict_brackets.py --nowcast-artifact` verifies family/mode/base model/lead/cutoff/SHA and uses `--as-of` for lead and quotes (`latest_book_quote(as_of=...)`), disables the Gamma fallback in backdated runs and passes AWC+IEM with exact deduplication. KLAX target 2026-11-10 smoke with synthetic METAR: highest p=1.000 in `74-75°F` (anchor 75°F), lowest p=0.957 in `68-69°F` (anchor 68°F); synthetic rows removed. Forward validation, future members and promotion missing; the comparison against the market is in the closed highest benchmark (next row).
- [x] Closed market benchmark v0 (`scripts/benchmark_closed.py`): 161 highest events (2026-10-04→11-08; 19 Denver 2026-10-04→22 resolved in KBKF excluded), YES prices at the local 06:00 cutoff normalized and target = bracket resolved as winner by the market; GFS lead1 baseline with Laplace smoothing 1: Brier 0.7783, log loss 1.7392, top-1 33.5%; market: Brier 0.5549, log loss 1.0598, top-1 57.8%; `station_mismatch_skips=19`, `stale_price_skips=0` with guards on YES sum >1.20 and last trade >360 min. **The baseline does not beat the market**; prices are not executable, without fees/fills, and the market has intraday information. This is the benchmark the model must beat.
- [x] Nowcast vs market benchmark (`--nowcast-cutoff`): 161 highest events (36 days × 5 stations minus the 19 Denver KBKF), nowcast walk-forward with point-in-time METAR, market-resolved target and market at the same cutoff. 15:00: Brier 0.2061 vs 0.2598, log loss 0.4751 vs 0.4652, top-1 85.1% vs 78.3%. 18:00: Brier 0.0169 vs 0.0086, log loss 0.1307 vs 0.0229, top-1 100% vs 99.4%. There is no uniform edge: at 15:00 it wins Brier/top-1 but loses log loss (KDEN helps, KHOU loses); at 18:00 the market wins Brier/log loss. With `--max-price-age-min 30` (n=157, 4 skips) KDEN n=17 holds; it is not stale >30 min, but it is a pocket of 17 events. `station_mismatch_skips=19`, `stale_price_skips=0`; **it is not economic edge** (normalized last-trade prices, without fees/spread/fills, observed timestamp proxy) nor forward validation. Lowest excluded: its ladders have YES sum 1.3–3.0 (stale); the benchmark discards sums >1.20 or last trade >360 min. Next: executable backtest and more stations/regimes.
- [x] Economic sensitivity v0 (`--economic`): buys at most one YES bracket per event at raw last-trade price + spread, rounded up to the cent, with taker fee `0.05·p·(1-p)`; there is no historical L2. Closed-event prices have **fidelity 15 min**, so the correct lag is **900 s**, not 60 s. Config 30 min freshness, +5¢, fee 5%, lag 900 s: point p 159 events, 55 trades, 65.5% wins, ROI +48.5%; `--economic-lcb` (Wilson 95%) 57 trades, 68.4% wins, ROI +41.3% (KDEN 12/16, +76.8%; KHOU 23.9%; KLAX 66.4%; KMIA 48.1%; KSEA 17.1%); +2¢ point 67 trades, 59.7%, +46.2%. Split point +5¢: 2026-10-04→31 +55.8% (44 trades), 2026-11-01→08 +30.3% (11 trades). **It is not executable edge:** `/prices-history` has no bid/ask or historical depth, the fill is an assumption, the 15:00 cutoff/threshold/LCB were chosen in-sample, and the price is still the last-trade of a 15 min bar. Mandatory next step: forward L2 snapshots at decision time and paper fills; without that, no trading. `src/polyweather/models/economics.py`, `scripts/benchmark_closed.py`.
- [x] Economic sensitivity grid (`benchmark_closed.py --economic-sweep`): a grid of `spread_cents × fee_rate × min_edge`, a single YES per event, without recomputing labels. 2026-10-04→11-08, 159 nowcast events (lag 900 s, freshness 30 min): ROI +32.8% to +61.4% across the grid (spread 2/5/10¢, fee 5%, min-edge 0.02/0.05/0.10); baseline −50.3% to −86.3%. It confirms that the nowcast pocket does not disappear with a 10¢ spread, but **there is still no historical L2, real fills or latency**; it is not executable edge.
- [ ] Forward microstructure: record the L2 book at the cutoff, ask size, simulated fills per level and capacity; blocks any conclusion of economic edge.
- [ ] Calibration: rolling window and clipping; beta evaluated (see next).
- [x] Beta calibration with ridge logistic regression on `log(p)`/`-log(1-p)`, `--calibration beta`; common window 2025-03→2026-11, n=6,164: Brier 0.7190 vs isotonic 0.7189, log loss 1.5006 vs 1.5026, ECE 0.0069 vs 0.0037; no material improvement and worse ECE, **not adopted**. Over the full window it starts later (n=6,514 vs 6,704) because the fit returns `None` at the beginning; `src/polyweather/models/calibrate.py`, `scripts/walk_forward_ensemble.py`.
- [x] Online isotonic calibration without leakage (weekly refit); on individual models it does not improve Brier (GFS/ECMWF), but on the 3-model ensemble it does: 0.7238 vs 0.7370 raw, n=6,704; monthly diagnostic: 2025-01 unstable (0.8044 vs 0.7750) with 500 pairs; corrected comparison on a fixed window 2025-03→12: 500=0.7214, 2,000=0.7214, 5,000=0.7213 (n=3,060); no material difference; default 500; 2026 not used in this comparison but already inspected in the global metrics; `src/polyweather/models/calibrate.py`.
- [ ] Model-market blend in logit; L2; temporal validation.
- [x] Per-bracket probabilities normalized from the empirical distribution; sum 1 over complete ladders; open tails included.
- [x] Parametric one-sided 95% Wilson `p_lcb` and `edge_lcb` in baseline and ensemble inference (minimum per bracket across components); it is not a joint interval nor does it cover regime; still needs propagating to calibration and coverage validation.
- [x] Model registry + reproducible artifacts + `model_version`; migration `0010_model_registry.sql`; canonical JSON artifact with `artifact_sha256`; `scripts/build_baseline_artifact.py` registers baselines and `scripts/build_ensemble_artifact.py` registers bundles with referenced components; inference `--artifact|--ensemble-artifact` verifies model/family, lead, PIT cutoff and registered sha (and each bundle component). Champion/promotion and per-version metrics missing.
- [x] Persisted predictions with `as_of`, `data_cutoff`, `features_hash`; migration `0008_predictions.sql`, `0009_prediction_quote_timestamp.sql` and `0011_book_quote_timestamp_check.sql` (`NOT VALID` constraint to avoid rewriting 8 legacy `book` rows without a timestamp; it does apply to new rows), `prediction_runs`/`bracket_predictions`, `scripts/predict_brackets.py --persist`; KLAX 2026-11-10 smoke with 22 rows, cutoff 2026-11-09 and 8 `book` quotes with timestamp (Gamma fallback without timestamp, explicit NULL); freshness guard `--max-book-age-seconds=900`: an old book is persisted as `book_stale` without edge; Gamma without timestamp remains as a price reference and also generates no edge (run_id=12). `model_version` is stored per run; registry v0 completed with lead1/lead2 baselines and lead1/lead2 ensemble bundles; 15 forward runs registered (baseline 17/20/22-26; ensemble 27-32; refresh 33/34), 506 rows, targets 2026-11-10/11; the evaluator excludes by default 4 legacy v0 runs (1/6/9/12, 88 rows); no run has a fresh `book` quote.
- [x] Evaluator of persisted predictions against settled labels: `scripts/evaluate_predictions.py` verifies unit and complete ladder, last label per station/day/statistic, and reports Brier/log loss/ECE/top-1; the market Brier uses only `book` quotes with non-null timestamp. Synthetic smoke run_id=21 (KLAX highest 2026-11-09, 11 brackets): Brier 0.0040, market Brier 0.0090, skill +0.5556; run deleted. Forward runs are already persisted, but their settled labels are missing (baseline 17/20/22-26; ensemble 27-32; refresh 33/34; targets 2026-11-10/11); the evaluator joins `model_versions` by default and excludes the legacy `residual-baseline-v0` (1/6/9/12) unless `--include-unregistered`.
- [x] Expansive walk-forward (train up to t-1; out-of-sample evaluation 2025-01-01→2026-11-09) with Brier, log loss, ECE, top-1, MAE and bias-MAE per station and pooled; `scripts/walk_forward.py`.
- [ ] Formal dev/val/test split; fixed dev 2025-03→12 implemented (`--eval-start`); 2026 is not a blind test because it was already inspected in the global metrics; forward test from 2026-11-10 and validation pending lock.
- [ ] Stability analysis: leads 1-6 measured (calibrated Brier 0.7238→0.8227, decreasing improvement); monthly measured (22/23 months improve with default 500, January unstable); lead 7 without common intersection; station validated 10/10 on the common window 2025-03→2026-11 (Brier delta −0.0004 to −0.0300); regime and comparison against the market missing.
- [x] Model document: assumptions, limitations, features; `docs/MODEL_CARD.md` (G2 not approved, forward pending, no edge conclusion).

### Gate G2

| Criterion | Threshold |
|---|---|
| CRPS vs raw ensemble | Significant improvement |
| Brier/log loss vs baseline | Significant improvement |
| ECE | < 0.02 |
| Calibration slope | 0.85-1.15 |
| vs market (Brier/log loss/RPS) | RPS no worse; at least one proper metric better, or an explicit no-edge conclusion |
| Stability | Does not depend on one station/month |
| Leakage | 0 violations |
| Latency | < 500 ms per market |

**G2 status 2026-11-10: not approved.** With 159 nowcast events (2026-10-04→11-08, cutoff 15, lag 900 s): RPS 0.1410 vs market 0.1455; Brier 0.2023 vs 0.2604; log loss 0.4707 vs 0.4677; ECE 0.0205 vs market 0.0092; calibration slope 1.443 (outside 0.85–1.15). Baseline: RPS 0.7106 vs market 0.3663, log loss 1.7392 vs 1.0558, ECE 0.0187 vs 0.0159, slope 1.065. CRPS against the raw ensemble and forward L2 missing. **Pure inference latency** (`scripts/benchmark_latency.py`, 2,000 iterations, 7 brackets): p50 0.062 ms, p95 **0.093 ms**, p99 0.116 ms, pass <500 ms; it does not include DB/network/process, so it does not close the end-to-end criterion. `--economic-sweep` is a sensitivity diagnostic with a single YES per event, not an edge validation.

**If it fails:** do not pass to economic backtest; simplify the model, improve labels or change the hypothesis. A model that merely ties the market does not justify takers; it may serve makers.

## Phase 3 — Backtest and Strategy

**Objective:** demonstrate (or refute) that the edge survives fees, spread, slippage and risk.

### Tasks

- [x] Nautilus entry-fill/settlement harness v0: `src/polyweather/execution/nautilus_backtest.py` loads a `BinaryOption`, executes a single IOC BUY at the first quote at/after `entry_ts_ns`, uses the native `PolymarketFeeModel`, `run_plan_backtest` consumes a shared `OrderPlan` without reinterpreting limit/quantity and, if `settlement_price` (0/1) is passed, injects `InstrumentClose(CONTRACT_EXPIRED)`; the engine settles by its own expiration order and `account_pnl` comes from the cash ledger. Verified: buy 10 @0.50 → fee 0.125; settlement 1 → +4.875; settlement 0 → −5.125 (`tests/test_nautilus_backtest.py`, CLI `scripts/backtest_nautilus.py`). **It is not yet a multi-event historical backtest**: quotes are caller input and there is no L2/latency/slippage.
- [x] Replay of real forward quotes: `PostgresStore.quote_window` returns one executable top-of-book per timestamp in `[start,end)` (last `quote_id` if duplicated; discards nulls, crossings and non-positive sizes), `execution/replay.py` converts to `Quote` with integer ns and `scripts/replay_quotes_nautilus.py` runs the harness without settlement or with settlement 0/1. Real smoke: 39 quotes in 12 s from one token; with 10 shares and limit 0.99 the fill was **5 @ 0.64, fee 0.0576** because the top size was 5, not 10. This exposes L1 capacity; **there is no L2 depth walk** or latency/slippage.
- [x] Paper fill L2 v0.2: `paper_fill_asks` walks asks, fee per level, shares/fill/notional/capacity; `plan_buy_order` (`src/polyweather/execution/strategy.py`) is the only strategy→order path (limit `min(0.999, p_lcb)` rounded to tick, minimum depth, `expected_edge`) and `execute_paper` consumes the same `OrderIntent`; the gate requires net edge ≥ `min_edge` before marking BUY or sending to live; `shadow_fills.py` crosses a persisted run with the full book saved at `as_of`, requires freshness and uses the shared plan (`logic_version=2`); by default it evaluates only `highest` (observed `lowest` books have asks 0.001 and are not executable), groups by event and keeps only the best `net_edge` (rest `DUPLICATE_EVENT`). `--persist` is idempotent by `(run_id,prediction_id,config_hash)` in `shadow_decisions`; `settle_shadow.py` settles against `settlement_labels` and computes P&L only from BUY, but **only if the group has exactly one winning bracket**; 0 or >1 are skipped as incomplete/overlapping. `shadow_cycle.py` orchestrates recent labels (window ending on the last complete day per station), `daily_refresh --build-only`, collector for **each target in the horizon**, `daily_refresh --force` after the books, highest fills per target and settlement; `--dry-run` does not touch network/DB. Synthetic smoke: two KLAX brackets, fills 0.06/0.08, one BUY and one duplicate; persist 2 and rerun 0; label 85°F → P&L 46.859 and duplicate without P&L; overlapping synthetic group → `invalid_groups=1`, no P&L. Forward smoke run 53: 55 highest brackets, 2 NO_EDGE, 0 BUY. It does not place orders. Missing cron/deployment, more forward days and outcome calibration.
- [x] Risk gate/preflight v0: `RiskLimits`/`RiskState`/`evaluate_order` approve, reduce or reject an `OrderPlan` by edge, minimum size, exposure per order/event/station/total and maximum open events; `preflight_orders.py` consumes the shared plan and emits approved intents against saved books or `--live-books`, without signing or sending; tick/min size come from the market metadata and if they are missing the row is skipped. Connecting real positions/fills and the CLOB execution adapter is missing.
- [x] Real L2 replay in Nautilus: `run_l2_entry_backtest` rebuilds each `book_snapshots` snapshot as `OrderBookDeltas` (clear + add) and lets the matching engine walk depth; `PostgresStore.book_window` returns the range's snapshots and `scripts/replay_l2_nautilus.py` allows comparison against the paper fill. Verified with 35 real snapshots from one token and with the exact snapshot of a 100-share shadow BUY decision: Nautilus gave **100 @ 0.10344** (4 fills: 25@0.09 / 25@0.10 / 40.6@0.11 / 9.4@0.12), equal to the paper `fill_average_price`; Nautilus fee 0.46323 vs paper 0.463244 due to per-level rounding. It is still a replay of recent snapshots, not a multi-event historical backtest.
- [x] Multi-event replay in Nautilus: `scripts/benchmark_closed.py --nautilus` rebuilds a synthetic L1 quote from the conservative fill (`last-trade + spread`, without historical L2), executes each selected trade in the engine and settles with the resolved outcome. 2026-11-02→08, 35 events, 30 min freshness, +5¢, fee 5%, lag 900 s: baseline 28 trades / 0 wins / −15.0879 pUSD with 5 shares, nowcast@15 10 trades / 8 wins / **+9.1165 pUSD**; engine P&L matches paper (`max_abs_diff` 0.000005). The 06:00 baseline loses all trades in this sample; it is not edge. Historical L2, latency and multi-event with executable data missing.
- [x] Shadow L2 reconciliation: `scripts/reconcile_shadow_l2.py` rebuilds the plan limit from `probability_lcb` + tick and repeats each BUY decision against the exact `book_observed_at` book. 3/3 BUYs reconciled without share or average price differences; Nautilus fee ≤ 0.000014 pUSD below paper; 0 skipped. It is the first direct measurement of fill model error, but with only 3 decisions and no latency.
- [ ] Fill model: L2 walk; without L2, conservative spread/slippage; probabilistic maker fill. **Partial:** the L2 walk is validated in the Nautilus harness, in `paper_fill_asks` and in 3 reconciled BUYs; the strategy's fill/latency/slippage model, more decisions and historical L2 data are missing.
- [ ] Strategy: fair value, net edge, `p_lcb`, sizing, caps; require edge > fee + slippage + margin and do not count rebate as base edge.
- [x] Kelly sizing v0: `kelly_fraction` uses `f*=(p_lcb-c)/(1-c)` with mean cost + fee; `size_order` converts `B·λ·f*·m_t` to shares with cap and minimum; `preflight_orders` does a probe, replans to the final size and lets the risk gate cut it. `--sizing fixed` keeps the baseline. Calibrating the dynamic multiplier is missing.
- [x] Risk manager v0 (paper): `RiskLimits` includes daily loss and drawdown; `RiskState` includes `realized_pnl_today`, `drawdown_fraction` and `halted`; `evaluate_order` rejects with `daily_loss_limit`/`drawdown_limit`/`halted`. `execution/portfolio.py` builds the portfolio from open shadow BUYs and settled P&L with a PIT cut (`run.as_of` or `now` with `--live-books`); `preflight --shadow-state` uses it and excludes the current run. Integrating live positions/fills, regional correlation and multiplier calibration is missing.
- [ ] Live risk manager: reconciled positions/fills, marked equity drawdown, per-region/correlation limits, operational kill switch and runbook.
- [ ] Maker vs taker: ablations; 1m/5m/1h markouts.
- [ ] Benchmark: mid, executable, climatology, ensemble, NBM.
- [ ] Walk-forward with costs; block bootstrap CI.
- [ ] Stress tests: forecast bust, stale, API, DST, corrections, liquidity.
- [ ] Capacity: volume/depth; market impact.
- [ ] Report: P&L, DD, Sharpe, hit rate, fill rate, fee sensitivity.

### Gate G3

| Criterion | Threshold |
|---|---|
| Net P&L | > 0 |
| 95% CI of P&L | > 0 |
| Period | ≥6 months or ≥300 trades, whichever comes first |
| Max drawdown | < 10% |
| Robustness | Positive in ≥3/5 stations; no dependence on one event |
| Costs | Realistic fees+spread+slippage |
| Sensitivity | Still positive with fee +50% or fill -30% |
| Complexity | No more than 2-3 edge levers |

**If it fails:** **no-go for takers**. Options: maker-only, negRisk arbitrage, research, or close. Do not "tune until it passes" with the test set.

## Phase 4 — Shadow Trading

**Objective:** validate live without capital, with real data and latency.

### Tasks

- [x] Persist predictions, quotes, simulated fills, P&L (manual cycle `shadow_cycle.py`: labels→collector→refresh→shadow→settle; scheduler `shadow_scheduler.py` deployed as a systemd service).
- [x] Local daily scheduler: configurable UTC wait (default 12:00), advisory lock, `shadow_cycle` subprocess, catch-up of one missed run on start, idempotent skip by success date or by today's `prediction_runs.as_of` (`--force` overrides it) and `ok/error` state in `data_health`; `--once` for cron and daemon mode. It does not implement blind retries; alerts come from `polyweather-health.timer`.
- [x] Intraday nowcast scheduler: `scripts/nowcast_intraday.py` runs every 10 min, only stations within the local window of 15:00 + 6 h, requires a PIT nowcast artifact with cutoff 15, persists the run and its shadow fills, is idempotent per station/target/version and uses an advisory lock; systemd timer included. Smoke with `--dry-run` and one KMIA inference without persisting; the first real run at 15:00 local and forward validation missing.
- [x] Local healthcheck: `scripts/healthcheck.py` evaluates real age per source (`now - last_ts`) with documented thresholds, distinguishes `critical`/`warning`, supports `--json`, `--strict`, `--max-age` overrides and webhook alerts with dedupe/cooldown/recovery; tests in `tests/test_ops_health.py` and `tests/test_ops_alerts.py`. It does not contact venues.
- [x] Local collector loop: `scripts/collector_loop.py` with 300 s/600 s/6 h intervals, advisory lock and `--once`; DSN only via `DATABASE_URL` in the subprocess environment, no credentials in argv/logs; real smoke 55 books, 129 METAR and 10 forecast runs, healthcheck without criticals. Deployed as `polyweather-collector.service` (systemd user) with restart.
- [x] Unified automation control plane: `polyweather.target` groups Postgres, collector, WSS, daily shadow scheduler and all timers; every unit is `PartOf` the target, and `make status`/`make stop`/`make restart` operate the whole paper/shadow stack. Promotion/rollback and live execution remain explicit human gates.
- [x] Webhook alerts: `src/polyweather/ops/alerts.py` with Slack/Discord payload, dedupe per source/severity, 900 s cooldown, single recovery and `.runtime/health_alert.json` state; synthetic `database:critical` alert if Postgres does not respond; `polyweather-health.timer` every 5 min. Incident runbook and tests with the user's real webhook missing.
- [x] Shadow report: `scripts/shadow_report.py` separates BUY/settled/unresolved, computes cost, fees, P&L, ROI and win rate per station/date and mean net edge; smoke 6 decisions (1 BUY KMIA, 5 `NO_EDGE`), 0 settled. Using it in the daily cycle and comparing against the backtest missing.
- [ ] Deploy collector/model/trader in shadow mode (simulated orders) with uptime and alerts: collector and scheduler deployed; ≥2 weeks uptime and forward comparison missing.
- [ ] Daily recalibration; drift.
- [ ] Weekly incident review.
- [ ] Verify cutoff, cancellations, resolution and reconciliation.

### Gate G4

| Criterion | Threshold |
|---|---|
| Duration | ≥2 weeks (ideally 4) |
| Shadow P&L vs backtest | Within the CI |
| Fill model error | < 20% in fill rate/slippage |
| Uptime | > 99% |
| Freshness | SLOs met |
| Critical incidents | 0 |
| Calibration | No significant degradation |

**If it fails:** fix and repeat; do not move to live.

## Phase 5 — Small Live

**Objective:** validate real execution, reconciliation and operation with bounded risk.

### Tasks

- [ ] Dedicated wallet; small bankroll; strict limits.
- [ ] Canary: 1 station, 1 bracket, minimum size.
- [ ] Daily reconciliation: orders, fills, fees, rebates, positions, balances.
- [ ] Manual redemption/position client; record timings.
- [ ] Daily review of P&L and slippage.
- [ ] Scale only with evidence; do not double the size out of "confidence".
- [ ] Incident runbook and tested kill switch.

### Gate G5

| Criterion | Threshold |
|---|---|
| Duration | ≥4 weeks |
| P&L vs shadow | Consistent |
| Slippage | ≤ expected + margin |
| Reconciliation | 100% of trades explained |
| Drawdown | < limits |
| Uptime | > 99% |
| Incidents | 0 unresolved critical |
| Fees/rebates | As modeled |

**If it fails:** return to shadow; reduce size; fix. Do not scale.

## Phase 6 — Auto-learning and Expansion

**Objective:** operate the continuous improvement cycle and expand coverage without degrading safety.

### Tasks

- [ ] Weekly challenger pipeline; automatic evaluation. **Partial:** `scripts/challenger_report.py` groups by `model_version` with one run per `(version,target,lead)` and `model_versions.data_cutoff < target_date` (also in Python), discards ladders with incomplete label/unit, requires `--min-ladders` and recommends based on Brier improvement; the report adds counterfactual economics per version and `promote_model` additionally requires settled counterfactual PnL and with `--persist` stores snapshots in `model_evaluations`. `scripts/promote_model.py` already applies/rolls back with gates and audit, and `predict_brackets.py --champion`/`daily_refresh.py` consume the ensemble champion. The weekly scheduler exists (`polyweather-challenger.timer`, Monday 16:00 UTC); forward settled labels and the first real promotion missing.
- [ ] Automatic promotion/rollback with gates; initial human approval. **Partial:** `scripts/promote_model.py` implements promotion/rollback with a challenger gate, counterfactual economic gate (`--min-settled`, `--min-net-pnl`), explicit confirmation, `model_promotions` audit, scope `(model_family, lead_days)` with a partial unique index and artifact/SHA verification; `predict_brackets.py --champion` already consumes `status='champion'`. The daily pipeline already uses the ensemble family champion per lead and falls back to the fresh bundle if it does not exist; the first real promotion with forward labels and the use of the champion in other paths remain.
- [x] Drift detection v0 and risk multiplier. **Partial:** `src/polyweather/models/drift.py` compares recent residuals vs a reference per station/model/lead; it requires a MAE ratio and absolute delta and only counts bias worsening; `scripts/drift_report.py` reports `ok/warning/drift/insufficient` with multipliers 1.0/0.5/0.0/0.0 (insufficient fail-closed, configurable). Smoke 2026-09-01→11-09: 200 scopes (166 ok), 34 warning/drift. The multiplier is already consumed with `preflight_orders --drift-json` (exact scope; `ensemble` requires all three members and takes the minimum; absent scope pauses; reports with `complete=false` or non-PIT/stale `end` are rejected). Migration 0019 adds `settlement_labels.revision`; `record_label` preserves corrections and `load_residual_points(label_as_of=...)` picks the current revision. `--persist` stores idempotent snapshots in `drift_reports`/`drift_scopes` and `polyweather-drift.timer` generates them daily. `preflight --drift-latest` consumes the latest PIT snapshot from the DB and `data_health.drift_snapshot` monitors the job. `drift_backtest.py` separates `pit` mode (filters `computed_at <= label_as_of` per cutoff) and `retrospective`. The retrospective smoke shows warning/drift with future absolute MAE greater than `ok`, but it is not PIT: historical labels were backfilled on 2026-11-10, so the strict mode has no sample. Prospective validation with live-captured labels and automating the chain to the executor remain (today preflight is still an explicit dry-run).
- [ ] Add "lowest temperature" to production. **Evaluated 2026-11-10:** same benchmark 2026-10-04→11-08, cutoff 15; only 5 baseline ladders and 1 nowcast after freshness/sum; market better (lowest baseline Brier 0.3717 vs 0.7602; nowcast n=1 0.0285 vs 0.0727) and 11 calibration pairs do not allow a conclusion. Parser/evaluation support exists, but the shortlist is **not expanded** until there are L2 books and more lowest labels.
- [ ] Add international stations (°C) and HKO.
- [ ] Evaluate London/Asia for liquidity and data.
- [ ] Evaluate Polymarket US (CLI) with its own adapter/API.
- [ ] Evaluate negRisk arbitrage and automatic redemption.
- [ ] Capacity/scale; review market impact.
- [ ] Quarterly review of rules/stations.

### Gate G6

| Criterion | Threshold |
|---|---|
| Automatic promotion | ≥3 cycles without regression |
| Rollback | Tested in < 5 min |
| New stations | Same G2/G3 gates per station |
| Drift | Detected and mitigated |
| Capacity | Increases without degrading slippage |
| Incidents | 0 critical from changes |

## 2. Cross-cutting Checklist

### Code

- [ ] Strict types; `ruff`/`mypy` (if adopted).
- [ ] Unit/golden tests for parser, brackets, fees, risk.
- [ ] Integration tests with fixtures; no real APIs in CI.
- [ ] Deterministic replay.
- [ ] Structured logs; no secrets.
- [ ] Versioned migrations.

### Model

- [ ] Temporal split; blind test only forward from 2026-11-10 (the 2026 history was already inspected; do not reuse it as a test). **Partial:** `evaluate_predictions.py --forward-only` applies the guard, rejects snapshots after 15:00 local + 15 min and deduplicates by `(model_version,target,lead,station)` keeping the last eligible one (`--all-runs`/`--no-decision-cutoff` audit duplicates); `build_forward_lock.py` freezes versions/SHAs and `--forward-lock` verifies them; `docs/FORWARD_LOCK.md` records the rule and the SHA. Sufficient forward sample missing.
- [ ] Baselines; not just "model vs model".
- [ ] Out-of-sample calibration.
- [ ] Metrics per station/tail.
- [ ] Limitations document.
- [x] Model registry and reproducible artifacts (v0: JSON + `model_versions`); promotion/rollback v0 in `scripts/promote_model.py` and consumption in `predict_brackets.py --champion`; the daily pipeline already integrates it in the ensemble path.

### Trading

- [ ] Fee model validated with a real fill.
- [ ] Conservative fill model.
- [ ] Limits per bracket/event/station/region/day.
- [ ] Cutoff and cancellation.
- [ ] Reconciliation and redemption.
- [ ] Tested kill switch.

### Ops

- [ ] SLOs and alerts.
- [ ] Runbooks: API down, stale, auth, drawdown, discrepancy.
- [ ] Tested backups/restore.
- [ ] Rotated secrets.
- [ ] Legal/eligibility review.

## 3. Decisions per Phase

| Phase | Decision | Criterion |
|---|---|---|
| 0 | Nautilus RC vs stable vs fallback | Smoke test |
| 0 | 5 stations | Liquidity/data |
| 1 | Open-Meteo vs NBM/HRRR | Coverage/cost |
| 2 | EMOS vs GBM vs hybrid | Walk-forward |
| 2 | Beta vs isotonic | Calibration |
| 3 | Maker-first vs taker | Simulation |
| 3 | Include lowest temp | Data/capacity |
| 4 | Scale stations | Shadow |
| 5 | Automate redemption | Risk/operation |
| 6 | Polymarket US | Legal/API |
| 6 | NegRisk arbitrage | Capital/contracts |

## 4. No-go Criteria

- Gate G0/G1 fails and there is no safe workaround.
- Model does not beat baselines or the market on any proper metric.
- Net P&L not positive with 95% CI.
- Edge disappears with fee +50% or fill -30%.
- Max DD > 10%.
- Edge concentrated in one station/month/event.
- Cannot reconcile/operate safely.
- Lack of regulatory clarity/eligibility.

**No-go is not failure:** it is the outcome that avoids losing capital. It is documented and a pivot (maker, arbitrage, research) or closure is decided.

## 5. Definition of Done per Phase

A phase is done when:

1. The code/artifact is versioned and reviewed.
2. The gate tests pass and are automated.
3. The documentation is up to date (including this roadmap).
4. There are metrics/dashboards for the gate.
5. There is a failure runbook.
6. The decision to proceed/pivot is recorded with evidence.
