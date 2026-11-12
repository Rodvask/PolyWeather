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
| Nautilus | `2.0.0rc9` pinned |

**Why these 5:** initial shortlist for diverse regimes (marine, gulf, front/elevation, marine, subtropical) and available US data (NBM/HRRR/GFS/ECMWF). The 30-day validation (`scripts/volume_report.py`) gives 5/5 ≥$10k/day: LA ~$39.0k, Houston ~$35.8k, Denver ~$30.5k, Seattle ~$30.1k, Miami ~$45.2k. Over 30 days NYC (~$57.5k) and Atlanta (~$35.3k) have more volume and remain rotation candidates; the shortlist is not "top-5 by volume", but a diversified base that passes the threshold. They are **not** the highest global volume ones: London (~$61.2k) and Hong Kong (~$92.0k) lead, but the international backfill is not solved.

**Why not international in v1:** more stations, °C units, fewer local models, special HKO and greater data complexity. It is added after testing the pipeline.

## Current Status (2026-11-10)

| Phase | Status | Gate | What is missing |
|---|---|---|---|
| **0 — Spikes** | Almost closed; not signed off | **G0 open** | Real fee with fill/paper, redemption, multi-day spread, historical sweep ≥200 resolutions |
| **1 — Data platform** | In progress | **G1 open** | Historical events, prices >7 d, data quality/leakage, Redis/lake; WSS quotes/trades already forward, L2 gaps still need measuring; IEM and labels already covered |
| **2 — Model v1** | In progress: baseline, nowcast, ensemble and market benchmark | G2 | On 161 highest events with aligned settlement (19 Denver KBKF excluded), and on a post-hoc nested 270-event expansion with KBKF (2026-09-15→11-08), the baseline loses against the market; the nowcast has no robust edge: at 15:00 it wins Brier/top-1 but loses log loss, and at 18:00 the market wins Brier/log loss. The expansion confirms the edge is concentrated in mid market-entropy; pooled log loss and slope still fail. It is not uniformly station-robust: KBKF/KDEN/KMIA support, KLAX/KSEA lose log loss, KHOU is mixed, and low's Brier CI includes zero. **It is not economic edge** because it uses normalized last-trade prices, without fees/spread/fills or forward validation; stations/regimes and an executable backtest are missing |
| **3 — Backtest/strategy** | In progress: paper fills/settlement v0, manual shadow cycle, Nautilus fill/settlement harness and replay of real L1 quotes; multi-event backtest, L2/latency and strategy missing | G3 | Depends on the model and the fill/fee model; the current signal has no executable economic edge |
| **4 — Shadow** | Partial: manual pipeline labels→collector→refresh→fills→settle, daily scheduler, healthcheck with webhook alerts and collector loop deployed on systemd | G4 | Missing uptime, runbooks, fill-vs-reality comparison and ≥2 weeks of forward |
| **5 — Small live** | Not started | G5 | Requires credentials, wallet and explicit authorization |
| **6 — Auto-learning** | Not started | G6 | Only after operating stably |

**Data available at the cut-off:** 188 active/future events and 534 closed, 174,548 METAR (2024-01-01→2026-11-09; includes 26,888 KBKF), 12,532 daily labels (includes 2,050 KBKF), 263,616 valid previous-run forecasts (3 models, leads 1-7, 2024-01-19→2026-11-16; includes 40,876 KBKF; 77 rows with a future issue-date discarded), 1,882,881 price points (including the 2026-08→10 backfill), 29,520 ensemble forecast values and 69 UMA resolutions from the aligned subset (2-8 Nov). They are enough to build the pipeline and the closed benchmark, **not** to conclude that there is edge: KBKF is now registered/backfilled and the 38 KBKF events are included in the 270-event post-hoc sample with 0 station mismatches; coverage of historical events/prices is missing, as are ensemble forecast vintage and forward validation; lowest ladders are stale (YES sum 1.3–3.0).

**Freshness not demonstrated:** `data_health.lag_s` is the lag computed at write time; it is not current freshness. Collectors are manual and `status='ok'` does not prove the G1 SLO. Real age is computed with `now() - last_ts`; at the cut-off, METAR already exceeds 60 minutes. Phase 1 remains **partial** and G1 **is not met**.

**Next work without waiting:** forward validation from 2026-11-10; monitor coverage with `scripts/forward_coverage.py` (counts runs/predictions/pairs/labels and forecast/L2 archive, without reading holdout values or metrics) and audit ladders with `scripts/audit_forward_predictions.py` (same eligibility as the scorer: lock/cutoff/last snapshot, unique labels, sum ±0.01, fail-closed primary coverage per station); KBKF is now registered/backfilled and included in the post-hoc highest sample, while the production shortlist remains 5; add lowest with executable quotes; the clean September highest expansion is done, while the August backfill is rejected by the settlement audit; accumulate ensemble/L2 forward (the collector already archives books every 5 min and forecast every 6 h); forward-A/B the ladder temperature calibrator, since its post-hoc gain is not promotion. **Blocked by data:** nowcast with future members (no historical ensemble 2024–2026), multi-day spread, real/paper/redemption fee (account/credentials), ensemble vintage (>3 days of retention) and live validation.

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
- [x] Install `nautilus_trader==2.0.0rc9` in an isolated venv; verify wheels/Rust. rc9 re-verified on 2026-11-12: full suite, v1 loader, v2 canary loader, WSS smoke.
- [x] Smoke test: discover an active weather event, load the `BinaryOption`, subscribe to the book, receive quotes/trades. Validated by `scripts/smoke_wss.py`: `QuoteTick`, managed book 19 bids/29 asks and `update_count` 49→51 in 20 s; no trades in the window.
- [x] Validate the shortlist with **30-day** volume, not just 24 h; `scripts/volume_report.py`: 5/5 ≥$10k/day (LA ~$39.0k, HOU ~$35.8k, DEN ~$30.5k, SEA ~$30.1k, MIA ~$45.2k).
- [ ] Measure median spread and depth of the shortlist on a multi-day sample; volume does not prove executability. **Partial:** `scripts/spread_report.py` (snapshot 2026-11-10) gives 5/5 ≤5¢ median (LA 1.70¢, HOU 1.95¢, DEN 0.60¢, SEA 0.60¢, MIA 1.30¢). Stored-book report `scripts/liquidity_report.py` (2026-11-10/11) confirms **highest** day-wide median spread **0.90–3.25¢**, median top depth **60–196**, 5/5 ≤5¢ both days; **lowest** remains non-executable (10–260 two-sided/473 on 2026-11-11, 0–25/55 on 2026-11-10, median spread **6–90.7¢**, KDEN 0 two-sided on 2026-11-10, KLAX 90.7¢). At the actual **cutoff** (`--cutoff-hour 15`, 2026-11-10) the highest is much thinner: only **2–4/11** brackets two-sided, median spread **0.40–35.95¢**, book age **7–258 s**; `--detail` shows two-sided depth only near the winner (KBKF 68–69°F 0.983/0.994; KHOU 76–77°F 0.991/0.997), while most other brackets are one-sided asks at 0.001; lowest books are **5.1–8.1 h stale**. Do not use day-wide medians as execution proof. Repeat after more days and with the repaired lowest collector.
- [x] Implement discovery guard: accept `version in {"v1","v2"}` and reject unknown versions with no silent fallback.
- [x] Verify metadata: `scripts/market_metadata.py` → 206 events/2,267 markets (1,903 v1 + 364 v2), 0 anomalies; min 5, tick 0.001/0.01, negRisk, feesEnabled and acceptingOrders; V2 has position IDs and a fee schedule. Real fee with a fill is still pending.
- [ ] Confirm real fee and min size with a paper fill/order; `takerBaseFee=1000` is not enough to validate the formula. **Partial:** native `PolymarketFeeModel` validated offline with a taker order and Gamma fee schedule (`tests/test_nautilus_fee.py`): matches `0.05·C·p·(1-p)` in pUSD; real fill/reconciliation still missing.
- [ ] Test paper order or data tester; verify how it reports resolution and redemption (`PolymarketPositionClient`/Deposit Wallet; not automatic).
- [x] Implement `SettlementSpec` + METAR parser (T group, body, `M`, rounding half-up, local day, `statistic`).
- [x] Implement °F/°C brackets and normalization; edge-case tests.
- [x] Register 51 city slugs (50 METAR + HKO) + Polymarket US (see `STATIONS.md`).
- [x] WSS market channel validated with the native data client (`scripts/smoke_wss.py`).
- [x] Test remaining APIs: IEM, Open-Meteo and HKO; Gamma/CLOB/AWC already used live. HKO `CLMMAXT`/`CLMMINT` returns complete historical rows and empty headers for unpublished months.
- [ ] Validate parser against available resolutions; **partially done:** 69/69 UMA resolutions confirmed in the aligned US subset (2-8 Nov), 0 mismatches, and **180/180** in the original 2026-10-04→11-08 window with KBKF registered (the pre-KBKF 161-event benchmark excludes the 19 KBKF events) and **275/275** expanded clean-window highest winners (2026-09-15→11-08, including 38 KBKF events) contain the METAR label value, with 0 station mismatches (`scripts/audit_settlement_alignment.py`); historical sweep ≥200 and non-US missing. Reproducible with `scripts/sweep_settlements.py`.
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
- [x] **Protocol V2 dual-read before 2026-11-23.** `polyv2-...` slug parsing (including `atomic`), version-scoped slug lookup, Gamma `positionIds`/`version`/`feeSchedule`/`resolutionStatus`, dual v1/v2 discovery, version-aware token IDs and storage, and both-protocol catalog/WSS/book collection. Verified 2026-11-12: 206 current/future events / 2,267 markets (1,903 v1 + 364 v2), 0 ladder or metadata anomalies; a live V2 market loaded in rc9 with `market_version=v2`, tick 0.01 and the correct position ID (`scripts/smoke_nautilus.py`). During overlap, `select_preferred_catalogs` keeps one ladder per station/date/statistic; V1 is the fallback until V2 covers ≥25% of its markets with two-sided books (minimum two), and a single V2 bracket cannot displace V1. It removed the duplicate KMIA v1/v2 ladders at inference (12→10 catalogs); the known historical windows are all v1, so the 180/180 and 275/275 audits are unchanged. Current V2 books are empty, so execution remains v1-gated.
- [ ] Redis Streams + cache; collector locks.
- [ ] Partitioned Parquet lake.
- [x] Gamma collector: active/future events, metadata, rules and brackets.
- [x] Gamma collector: closed events and historical slug backfill. **Partial:** 214 events (180 highest from 2026-10-04→11-08 + 34 lowest from 2026-11-02→08), 2,354 markets and 631,166 price points at 15 min; `scripts/backfill_closed_events.py`; 2025 history closes separately below; still needs extending to more stations. Lowest ladders are stale and stay out of the benchmark.
- [x] CLOB collector: `/book` REST books for the shortlist, persisted as PIT snapshots.
- [x] CLOB WSS forward collector: native data client, 20 events / 220 tokens (current + next per city/kind), quotes and trades in append-only tables; discovery by each city's local date and writer with retry; initial smoke 45 s with 854 quotes and health `wss=ok`; `scripts/collect_wss.py` and `polyweather-wss.service`. **Partial:** 0 trades in the window and p95 measurement of L2 gaps still pending.
- [x] Feed gap/event-age/liveness report: `scripts/data_gap_report.py --start 2026-11-10T17:38:09Z --end 2026-11-10T18:38:09Z --warmup-minutes 20` (cut `received_at`/`created_at <= end`; counts only change with backfill) over 44,082 valid quotes (98 tokens): event gaps p95 0.370 s, p99 0.820 s, max 14.283 s; **global reception gaps** p50 0.025 s, p95 0.359 s, p99 0.791 s, max 31.411 s, 2 >5 s and 0 >120 s (there was no 12 min stall); event age p50 0.012 s, p95 0.043 s, p99 0.144 s, max 725.236 s; 10,358 quotes without depth and **611 extra rows with the same `(token_id, observed_at)`**. REST books: 660 valid, 328 one-sided; event gaps p95 0.074 s, p99 309.391 s; **insert/polling** (`insert_gap_kind=rest_polling_5min`) p50 312.764 s due to the 5 min REST cycle (not WSS liveness); age p50 1.280 s, p95 2.683 s; 0 duplicate timestamps. Event gaps measure market activity; reception gaps measure collector continuity. Event age **is not pure latency**: the 725 s maximum is a row with an old timestamp and a different state. **Partial:** 24 h window missing, distinguish snapshot from delta and exclude illiquid tokens.
- [x] Live METAR collector: aviationweather JSON; revisions, `report_type` and `is_correction` persisted.
- [x] IEM and labels backfill: 174,548 METAR reports (type 3 routine / type 4 SPECI; includes 26,888 KBKF) and 12,532 daily labels (includes 2,050 KBKF) 2024-01-01→2026-11-09; 69/69 UMA resolutions of the aligned subset (2-8 Nov), 180/180 in the original window (KBKF registered; the pre-KBKF 161 benchmark is separate) and 275/275 expanded clean-window highest winners (including KBKF) contain the label value; `scripts/backfill_iem.py` and `scripts/backfill_labels.py`.
- [x] Live forecasts collector: Open-Meteo ensemble GFS/ECMWF; 10 runs/29,520 values; dedupe by `content_hash`. **Partial:** `run_time` is not available; vintage backfill and NBM/HRRR evaluation missing.
- [x] Forecast backfill: deterministic Previous Runs, 263,616 valid rows (GFS/ECMWF/ICON, leads 1-7, 2024-01-19→2026-11-16; includes 40,876 KBKF rows); `run_time` not available, `fetched_at` used as a conservative bound; 77 rows with a future issue-date discarded.
- [x] Official NWS CLI collector (Polymarket US): `scripts/collect_cli.py` queries `api.weather.gov` for KNYC/KMDW/KSFO/KMIA/KLAX, parses local date and high/low in °F, **discards `TODAY` preliminaries** and persists only `YESTERDAY` finals as `nws_cli` labels (`cli-v1`, `input_source=nws_api:<product_id>`); it never relabels global stations. 5 products/10 labels from 2026-11-09. `nws_cli` health 36 h; integrated into the collector loop every 6 h.
- [x] HKO historical collector/backfill (even though v1 does not use it): `src/polyweather/data/hko.py` parses `CLMMAXT`/`CLMMINT` CSV and accepts only completeness `C`; `scripts/backfill_hko.py` writes `source=hko` labels idempotently. Smoke 2026-09: 60 labels (30 highest + 30 lowest), rerun inserted 0; 2026-11 returns empty headers, so this is a monthly backfill, not a live current-month collector.
- [x] CLOB `/prices-history` backfill for the shortlist: 110 tokens/194,086 points, window ≤7 d at 1 min; plus 2,354 closed tokens/631,166 points at 15 min; idempotent. Lowest stale (YES sum 1.3–3.0), not benchmarkable.
- [x] Data API backfill: v2 cursor client (`src/polyweather/data/data_api.py`) and `scripts/backfill_data_api.py` for condition-level trades plus per-wallet activity (`user` is required by `/v2/activity`). Smoke 2026-08 Miami: **1,902 taker trades / 244 wallets / 1,902 distinct transactions**, **62 activity rows** (57 `TRADE`, 5 `REDEEM`) for 10 wallets; rerun 0 inserts. Timestamps are block seconds (**1 s resolution**); 449 trades share a second with 1,453 unique timestamps, so same-second rows are not duplicates. `data_api_trades`/`data_api_activity` are separate from `trade_ticks` (wallet `side` ≠ WSS `aggressor_side`). Activity is wallet-anchored and capped by `--activity-wallets`; not a global activity mirror. The feed has no per-fill id, so identical rows in one transaction collapse in the stable hash. Historical Data API feeds do not write `data_health` (no live-freshness SLO; zero-row backfills must not create warnings).
- [x] Event backfill from Jan-2025; handle slug changes (early ones like `jan-22` vs current) and low density in 2024/early 2025. `--discover` walks the closed `weather` listing with `start_date_min=start-7d`, filters the daily-temperature title, and derives the target day from the slug, using `endDate` for the missing/stale year and as a fallback. 2025 highest (listing-discovered): **853 events / 5,970 markets / 1,385,538 price points** at 15 min, **0 failures**; discovered `jan-22`, `jan-23-25`, `jan-26-2024` and `new-york-city` variants; `build_event_catalog` parses them with `endDate` as the year reference. A target-date regression (NYC May 12, `endDate` May 13 12:00Z) added 672 points in the correct window; full rerun inserted 0.
- [ ] Data quality: freshness, gaps, duplicates, revision, timezone/DST. **Partial:** `scripts/data_quality_report.py` audits catalog validity, price coverage/fidelity, snapshot revisions, label coverage and local-day/DST alignment. 2025: 853 events / 849 catalogs; **5,970 tokens, 0 missing prices, 100% 15 min**; 4,366 labels cover 33/33 catalogs on the six labeled stations; no snapshot revisions. **352 catalogs invalid:** 321 unit mismatches (London °F labels vs °C station), 320 empty ladders, 47 unsupported labels, 3 ladder-shape errors; 21 events have `endDate` outside the station-local target day (close-time boundaries; targets align with slug dates) and 4 fall on DST transitions. Remaining: historical unit/label normalization and `endDate` timezone policy.
- [x] Leakage tests: no feature with a future timestamp. `observed_so_far_f` filters reports outside `[local day start, local cutoff)` in the feature layer, independent of the store query; regression tests cover previous-day, exactly-at-cutoff and after-cutoff METARs. `scripts/leakage_audit.py` (`make leakage`) audits persisted runs against `as_of`: `data_cutoff < target`, `data_cutoff <= as_of` date, nowcast not before local cutoff, no prediction after the station-local target day, and no book/shadow quote observed after `as_of`. 42 runs / 2,244 bracket predictions: **0 violations**.
- [x] Base dashboard: coverage, lag, gaps. `scripts/ops_dashboard.py` (`make dashboard`, `polyweather-dashboard.timer` every 15 min) writes a self-contained `artifacts/dashboard/latest.html` + `.json` from Postgres only. It reports health with real age (`now - last_ts`), core table coverage, latest quote/book/label/prediction timestamps, and quote/receipt/book/insert gaps with warmup. 24 h smoke: **0 critical / 3 warning / 13 healthy**, 1,520,319 quotes and 27,026 books; quote event gaps p95 0.24 s, quote receipt gaps p95 0.23 s (max 65 s), book event gaps p95 0.06 s; book inserts p95 313 s is the 5-min REST poll, not WSS liveness. The 3 warnings are `forward_score=degraded`, `labels_iem=degraded` and stale `metar_iem` (49.5 h > 36 h). No server, JavaScript or external assets.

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

**Audit `make gate` (2026-11-12): FAIL.** `scripts/gate_g1.py` evaluates the table from Postgres and a real Nautilus replay. The gate requires `--hours >= 24`, records the quote/METAR/label/replay windows in JSON, and `--live-gamma` compares the latest snapshot with the live current/future listing by market id and token. Results: active markets **2,267/2,267** current/future with 0 missing and 0 token mismatches; quote event gaps **p95 0.24 s / max 35.97 s** over 1.46M gaps; price history **3,385,513 points / 12,064 tokens, 0 gaps > 1 day**; settlement labels **180/180 (100%)**; leakage **0 violations / 42 runs / 2,244 predictions**; deterministic replay **two identical runs** over 2026-11-08 (`sha256 c65f72e4202cfc26`); configured load **5.50 CLOB `/book` req/10 s (0.37% of 1,500)** and **1.25 Gamma req/10 s (0.25% of 500)**. The only failed criterion is METAR freshness: rolling 24 h per-station latest-AWC-report age **p95 68.0 min (KSEA), 63.0 min combined, max 113.0 min** against p95 < 60 min. The full period since the first AWC fetch has **p95 692.7 min / max 833.7 min**, exposing the real 2026-11-10 02:43→15:47 collector outage that the rolling window would otherwise hide. Remediation applied: live METAR cadence **600 → 60 s**; stored report timestamps project p95 ≈ 57 min for a 60 s poll before source-publication delay, so the gate stays open until a full 24 h window is measured under the new cadence. Runtime 429s are not persisted, so the rate check is a static cadence budget.

**If it fails:** reduce scope (fewer stations) before proceeding; do not train on incomplete data.

## Phase 2 — Model v1

**Objective:** a calibrated distribution of the settlement, with an honest benchmark.

### Tasks

- [x] Baselines: persistence, NBM and raw ensemble. **NBM:** previous-run lead1 for 5 stations (7,630 history rows, 2024-10-08→2026-11-09; 250 forward rows) scores Brier **0.7068**, log loss **1.5617**, top-1 **42.2%**, RPS 0.6348 on the 161 closed highest events (GFS 0.7783/1.7392/33.5%/0.7106; market 0.5549/1.0598/57.8%/0.3654); it improves the deterministic baseline but still loses to the market, and its slope 1.2531 fails the 0.85–1.15 gate. **Persistence:** 10,440 derived previous-day rows (2024-01-02→2026-11-10) score Brier **0.8778**, log loss **2.1405**, top-1 **19.3%**, RPS 1.0489, MAE 3.64°F; it is the weakest baseline and its slope 0.7686 also fails. Both are research baselines, not promoted.
- [x] Empirical climatology per station/statistic/month with pooled fallback; `scripts/walk_forward.py` evaluates it as a baseline.
- [x] Empirical residual baseline corrected by bias, monthly/pooled fallback and per-bracket probabilities over live ladders; `scripts/train_baseline.py` and `scripts/predict_brackets.py`.
- [ ] EMOS per station/lead. **Blocked by historical ensemble coverage:** `forecast_runs` only has 2026-11-10→13 (60 runs, 5 stations, GFS/ECMWF, 3 days of validity); there is no 2024–2026 archive to fit/evaluate EMOS walk-forward. Not implemented.
- [x] Student-t residual with EWMA bias state v0: `src/polyweather/models/student_t.py` fits `observed = forecast + bias + scale·T(5)` with a 180-day EWMA bias state, an unweighted scale over all prior residuals, month-specific then pooled groups, and an `as_of` cutoff that excludes the target and future labels. Full 161 closed highest events: GFS lead1 Brier **0.7670**, log loss **1.7005**, top-1 **34.8%**, RPS 0.7206, ECE 0.0134, slope 0.9127; NBM lead1 0.7244/1.5953/36.7%/0.6656, ECE 0.0075, slope 1.0188. The config was selected on the first half (2026-10-04→10-20, 68 events) by log loss under a 0.85–1.15 slope gate; the 93-event second half (2026-10-21→11-08) is the only blind result: GFS empirical 0.7899/1.7985/32.3%/0.7410, ECE 0.0183, slope 0.9989; GFS t 0.7855/1.7883/35.5%/0.7671, ECE 0.0129, slope 0.8344; NBM empirical 0.7053/1.5568/45.2%/0.6230, ECE 0.0296, slope 1.3468; NBM t 0.7393/1.6417/33.3%/0.6616, ECE 0.0125, slope 1.1291; market 0.5415/1.0563/59.1%/0.3692. GFS t vs empirical ΔBrier −0.0044/Δlog loss −0.0102/Δtop-1 +3.2 pp/ΔRPS +0.0261; its slope 0.8344 fails. NBM t vs empirical +0.0340/+0.0849/−11.8 pp/+0.0386; its slope 1.1291 passes. On the full sample, GFS t beats GFS empirical on Brier/log loss/top-1/ECE and both slopes pass, but loses RPS; NBM t loses Brier/log loss/top-1/RPS and only improves ECE/slope. Not promoted. `scripts/benchmark_closed.py --distribution student_t`.
- [x] Equal-weight ensemble of GFS+ECMWF+ICON probabilities over the common ladder; walk-forward lead1 2025-01-01→2026-11-09: 6,754 predictions, ensemble Brier 0.7371 vs GFS 0.7773 / ECMWF 0.7839 / ICON 0.7688; `scripts/walk_forward_ensemble.py`.
- [x] Ensemble at inference with gate: 3 artifacts with the same `data_cutoff` (not the same build wall-clock), bundle registered with SHA and verified components; `p_lcb = min(p_lcb_componentes)` per bracket; `model=ensemble` and components in `features_hash`/`config`; runs 27 (KLAX target 2026-11-10) and 28-32 (5 stations target 2026-11-11); 0 fresh `book` quotes and no settled labels. `scripts/build_ensemble_artifact.py`, `scripts/predict_brackets.py --ensemble-artifact`, promotion/rollback in `scripts/promote_model.py` and `predict_brackets.py --champion`; the daily pipeline uses the ensemble champion per lead; forward comparison missing.
- [x] Daily pipeline `scripts/daily_refresh.py`: cutoff = last settled label, builds/reuses baseline + ensemble artifacts per lead, verifies registry/SHA/cutoff/lead/min_samples, non-default `--min-samples` versions with a `-minN` suffix, `--shortlist` of 5 stations, `prediction_run_exists` to avoid duplication; `--force` creates a fresh run for the shadow cycle. Runs 33/34 persisted and second execution skip-only. Scheduler, retries/alerts and promotion missing.
- [ ] Intraday nowcast (observed maximum + future members). **Blocked by historical coverage:** `forecast_runs` only has forward ensemble from 2026-11-10 (30 runs, 5 stations, 2 models, 51 members, 3 days of validity); no 2024–2026 archive exists for walk-forward. No other in-sample variant is implemented; the collector already archives a snapshot every 6 h and it must accumulate before evaluating.
  - [x] METAR point-in-time nowcast v0: reconstructs the extreme with reports `observed_at_utc < cutoff` local; anchors `highest` = max(observed, forecast) before 15:00 and observed after, `lowest` = observed. MAE with GFS lead1 (5 stations, 10,260 samples): highest 2.297°F forecast → 1.777 at 12:00 → 0.467 at 15:00 → 0.019 at 18:00; lowest 2.997°F → 0.583 at 12:00 → 0.474 at 18:00. `src/polyweather/models/nowcast.py` and `scripts/walk_forward_nowcast.py --skip-brackets`.
  - [x] Nowcast bracket walk-forward (train up to t-1, evaluation 2025-03-01→2026-11-09, local ladder centered on the forecast): 15:00 cutoff Brier 0.2515 vs 0.7731 for the forecast, top-1 0.841 vs 0.319 (n=6,190); 18:00 cutoff Brier 0.1059 vs 0.7731, top-1 0.942 vs 0.319 (n=6,190). The 15:00 cut was chosen by looking at the same history (in-sample selection); the observation timestamp is used as an availability proxy, there is no publication vintage, and it was not compared against market price.
  - [x] Nowcast artifact `metar_nowcast_empirical_residual` + registry: `scripts/build_nowcast_artifact.py --cutoff-hour 15 --end 2026-11-09` produced 10,260 samples, 130 groups, `data_cutoff=2026-11-09`, sha `658ab1f4be7d…`; `predict_brackets.py --nowcast-artifact` verifies family/mode/base model/lead/cutoff/SHA and uses `--as-of` for lead and quotes (`latest_book_quote(as_of=...)`), disables the Gamma fallback in backdated runs and passes AWC+IEM with exact deduplication. KLAX target 2026-11-10 smoke with synthetic METAR: highest p=1.000 in `74-75°F` (anchor 75°F), lowest p=0.957 in `68-69°F` (anchor 68°F); synthetic rows removed. Forward validation, future members and promotion missing; the comparison against the market is in the closed highest benchmark (next row).
- [x] Closed market benchmark v0 (`scripts/benchmark_closed.py`): 161 highest events (2026-10-04→11-08; 19 Denver 2026-10-04→22 resolved in KBKF excluded), YES prices at the local 06:00 cutoff normalized and target = bracket resolved as winner by the market; GFS lead1 baseline with Laplace smoothing 1: Brier 0.7783, log loss 1.7392, top-1 33.5%; market: Brier 0.5549, log loss 1.0598, top-1 57.8%; `station_mismatch_skips=19`, `stale_price_skips=0` with guards on YES sum >1.20 and last trade >360 min. **The baseline does not beat the market**; prices are not executable, without fees/fills, and the market has intraday information. This is the benchmark the model must beat.
- [x] Nowcast vs market benchmark (`--nowcast-cutoff`): 161 highest events (36 days × 5 stations minus the 19 Denver KBKF), nowcast walk-forward with point-in-time METAR, market-resolved target and market at the same cutoff. 15:00: Brier 0.2061 vs 0.2598, log loss 0.4751 vs 0.4652, top-1 85.1% vs 78.3%. 18:00: Brier 0.0169 vs 0.0086, log loss 0.1307 vs 0.0229, top-1 100% vs 99.4%. There is no uniform edge: at 15:00 it wins Brier/top-1 but loses log loss (KDEN helps, KHOU loses); at 18:00 the market wins Brier/log loss. With `--max-price-age-min 30` (n=157, 4 skips) KDEN n=17 holds; it is not stale >30 min, but it is a pocket of 17 events. `station_mismatch_skips=19`, `stale_price_skips=0`; **it is not economic edge** (normalized last-trade prices, without fees/spread/fills, observed timestamp proxy) nor forward validation. Lowest excluded: its ladders have YES sum 1.3–3.0 (stale); the benchmark discards sums >1.20 or last trade >360 min. Next: executable backtest and more stations/regimes.
- [x] Post-hoc nested expanded closed highest sample: backfilled 2026-09-15→10-03 (95 events, 290,525 price points). KBKF is now registered and backfilled (26,888 METAR, 2,050 labels, 40,876 forecasts). Clean window 2026-09-15→11-08 has **275/275 checked** settlement matches, **0 station mismatches**, and **270** eligible nowcast events (38 KBKF baseline; 37 pass the nowcast filter; 5 skipped: 4 stale and 1 without a 15:00 market ladder, KBKF 2026-09-17). At 15:00: Brier **0.2349** vs market **0.2902**, log loss 0.5223 vs **0.5194**, top-1 **85.2%** vs 77.4%, RPS **0.1514** vs 0.1602, ECE **0.0185** vs 0.0104, slope **1.4065** (fails). Market-entropy mid (n=90): 0.2348/0.5166/0.1491 vs 0.3485/0.6142/0.1922, Brier delta CI **[−0.2108,−0.0227]**; high (n=89) and low (n=91) Brier CIs include zero; high's nowcast point estimates are lower on all three but not significant, while the market wins low's Brier/log loss/RPS. Low's 157-event interval [+0.0192,+0.0275] is not stable. **Not uniformly station-robust:** KBKF n=37 supports on Brier/log loss (0.3302 vs 0.4414; 0.6767 vs 0.7948), KDEN n=17 supports (0.2103 vs 0.4592; 0.5580 vs 0.7989), KMIA supports (0.1140 vs 0.2187; 0.3451 vs 0.4100), KHOU is mixed (0.2241 vs 0.2270; 0.4488 vs 0.4066), and KLAX/KSEA lose log loss (0.2136 vs 0.1057; 0.9667 vs 0.8783). The original 161-event benchmark remains the G2 headline; this expansion is nested/post-hoc, not independent validation. The August extension (225 events, 583,752 points) was **rejected** after audit: 14/439 winner mismatches are independent of the station registry; not used. **Not promotion:** inspected 2026, normalized last-trade market, no L2/fees.
- [x] Nowcast ladder temperature-scaling diagnostic (`--nowcast-temperature`): a single temperature fitted only on prior events (min 30, grid 0.40–2.00, log-loss objective) selects 0.70/0.75 for 236 events and 1.00 for 34 on the 270-event post-hoc sample. Walk-forward: Brier **0.2277** (base 0.2349), log loss **0.4741** (base 0.5223; market 0.5194), RPS **0.1426** (base 0.1514), ECE **0.0056** (base 0.0185), slope **1.0115** (base 1.4065), top-1 85.2%. In-sample T=0.75: 0.2260/0.4656/0.1414/0.0038/1.0019. Date-cluster bootstrap (2,000) temperature vs base: Brier delta **[-0.0154,+0.0010]** (includes zero), log loss **[-0.0763,-0.0176]**, RPS **[-0.0150,-0.0020]**. **Not promotion:** post-hoc and not station-uniform (KSEA Brier 0.5152 vs 0.4968, log loss 0.9931 vs 0.9667, ECE 0.0248 vs 0.0185, slope 0.791 vs 1.106; high market-entropy tercile worse; late half CIs include zero; per-station T is worse pooled at 0.2390/0.5129 and is not adopted); forward A/B still missing. `src/polyweather/models/calibrate.py`, `scripts/benchmark_closed.py`.
- [x] NO-side / relative-value research (no order path): for bracket `i`, `NO_i` pays 1 unless `i`. In observed two-sided books, `NO ask = 1 - YES bid` and `NO bid = 1 - YES ask`, so evaluate top-of-book NO edge as `b_i - p_i - fee` from the existing YES books; do not duplicate the collector unless that complement breaks. A low `p_i` alone does not create edge. `YES_k + NO_j` pays 2 if `k`, 0 if `j`, and 1 otherwise: it is a long-`k`/short-`j` relative bet, not a hedge. Buying NO on every `j != k` plus `YES_k` replicates `2*YES_k + (n-2)` cash. A conservative NO LCB is `1 - p_upper`, **not** `1 - p_lcb`; `predict_brackets` now stores `probability_ucb` (migration 0020, one-sided Wilson upper bound), so NO execution is no longer blocked by the missing upper bound. `scripts/no_side_report.py` implements the read-only diagnostic (`yes_bid - p_ucb - fee`, `NO ask = 1 - YES bid`, fresh cutoff book, nowcast-only) and rejects a run whose `as_of` is after the station cutoff. PIT per-station runs at each 2026-11-10 cutoff (5×22=110): 1 candidate (KSEA `56-57°F`, yes bid 0.470/size 5, `p_ucb=0.1230`, fee 0.01246, net edge +0.3345, book age 284.5 s; label 58°F, post-hoc win), 14 no-edge, 80 no-bid, 14 stale, 1 one-sided YES (KDEN lowest 34–35°F). Still blocked by executable depth, worst-case event risk and forward validation; the candidate is 5 shares and post hoc. The earlier single 110-bracket run with `as_of` after cutoff is rejected by the guard and is not evidence. Evaluate only stations with a fresh primary nowcast at the cutoff (15-minute grace) and enforce a maximum model age; an old ensemble run (e.g. 06:52 local) must not be compared with a post-result book, and run 218 must not be forced onto a station without nowcast coverage. Check that depth mirrors the YES side; otherwise capture NO L2. Size by worst-case scenario and enforce event-level risk; forward labels and paper fills are still required. **Forward 2026-11-11 scan:** PIT runs 327–331 (110 brackets), requiring a two-sided uncrossed YES book before using `NO ask = 1 - YES bid`, produced 5 candidates: KMIA lowest 72–73 (+0.0360, bid 0.103, size 5) and 74–75 (+0.2169, bid 0.370, size 5); KHOU highest 74–75 (+0.8615, bid 0.967, size 30) and lowest 60–61 (+0.0383, bid 0.930, size 16); KSEA highest 66–67 (+0.0200, bid 0.985, size 18.32); 19 no-edge, 85 no-bid, 1 one-sided YES (KDEN lowest 31°F or below). Labels pending; the KHOU 0.86 gap is a model-market disagreement, not evidence. No orders. **Relative-value research 2026-11-11:** `scripts/relative_value_report.py` evaluates ordered `YES_k + NO_j` pairs with `p_lcb_k`/`p_ucb_j`, both taker fees, the mirrored NO ask and binding capacity `min(ask_size_k, bid_size_j)`; PIT runs 327–331 produced **9 candidates across 48 pairs** (top KMIA lowest 76–77→74–75 +0.5031, capacity 5; KHOU highest 76–77→74–75 +0.8280, capacity 23.5). Research only; no order path and no executable edge.
- [x] Economic sensitivity v0 (`--economic`): buys at most one YES bracket per event at raw last-trade price + spread, rounded up to the cent, with taker fee `0.05·p·(1-p)`; there is no historical L2. Closed-event prices have **fidelity 15 min**, so the correct lag is **900 s**, not 60 s. Config 30 min freshness, +5¢, fee 5%, lag 900 s: point p 159 events, 55 trades, 65.5% wins, ROI +48.5%; `--economic-lcb` (Wilson 95%) 57 trades, 68.4% wins, ROI +41.3% (KDEN 12/16, +76.8%; KHOU 23.9%; KLAX 66.4%; KMIA 48.1%; KSEA 17.1%); +2¢ point 67 trades, 59.7%, +46.2%. Split point +5¢: 2026-10-04→31 +55.8% (44 trades), 2026-11-01→08 +30.3% (11 trades). **It is not executable edge:** `/prices-history` has no bid/ask or historical depth, the fill is an assumption, the 15:00 cutoff/threshold/LCB were chosen in-sample, and the price is still the last-trade of a 15 min bar. Mandatory next step: forward L2 snapshots at decision time and paper fills; without that, no trading. `src/polyweather/models/economics.py`, `scripts/benchmark_closed.py`.
- [x] Economic sensitivity grid (`benchmark_closed.py --economic-sweep`): a grid of `spread_cents × fee_rate × min_edge`, a single YES per event, without recomputing labels. 2026-10-04→11-08, 159 nowcast events (lag 900 s, freshness 30 min): ROI +32.8% to +61.4% across the grid (spread 2/5/10¢, fee 5%, min-edge 0.02/0.05/0.10); baseline −50.3% to −86.3%. It confirms that the nowcast pocket does not disappear with a 10¢ spread, but **there is still no historical L2, real fills or latency**; it is not executable edge.
- [x] Forward microstructure (`scripts/forward_microstructure.py`): for the primary nowcast on 2026-11-10, 5 runs, 55/55 `highest` ladders had a stored book at the station cutoff (max age 284.5 s, no missing/stale). Only 1/55 brackets had raw L2 depth: KSEA `54-55°F`, limit 0.822, best ask 0.526 (size 5, spread 0.228), 100 shares filled at 0.57346 across 5 levels, fee 1.21497, raw depth at limit 234.84 shares / 156.54 notional. **Deployable capacity was 0:** mid 0.412, no asks within 2 ticks of mid, so `capacity_10pct=capacity_25pct=0`; depth within 2 ticks of best ask was 40.4. The 100-share fill is a raw L2 walk, not a policy-compliant size. Other 45 were `no_limit` and 9 `no_depth`. The per-level walk is persisted in `artifacts/forward/microstructure-2026-11-10.json`. **Not edge:** one target only, and no latency/queue model.
- [x] Actionable capacity filter: `plan_buy_order` caps quantity to `max_depth_fraction` (default 10%) of visible depth and to depth within `max_impact_ticks` (default 2) of mid, then requires the capped quantity to meet `min_order_size`; it returns no plan otherwise. `OrderPolicy` exposes both controls, production callers pass `best_bid`, and the config hash includes them. The only 2026-11-10 raw-depth bracket (KSEA, 228-tick spread) would be rejected. Tests cover the 10% cap, the 2-tick cap, a wide-spread rejection, and invalid policy bounds.
- [ ] Lowest L2 at cutoff: `--statistics highest,lowest` found all 55 lowest books stale on 2026-11-10 (last capture 14:51 UTC; 19k–30k s old at cutoff). The collector loop now runs `collect.py --kind both` every 240 s on a fixed cadence. After restarting the daemon, live cycles at 15:05:40 and 15:09:40 UTC each captured 55 highest + 55 lowest books, 0 failures. Historical audit: the 2026-11-10 lowest ladders only have books at 14:26–14:51 UTC (110 rows), while highest books run continuously to 23:56 UTC; this was a collector coverage gap, not a lowest-model result or a market-lifecycle cutoff. At 14:26 UTC the lowest market snapshot still had `closed=False` and `accepting_orders=True`, and it closed only on 2026-11-11 09:12 UTC; `end_date=12:00 UTC` is shared with highest and is not a trading cutoff. The current loop captures 110 books/run (55 highest + 55 lowest; verified at 17:01–17:21 UTC on 2026-11-11). Still pending: verify a `lowest` book at a station-local cutoff and include it in the forward audit. On 2026-11-11 (standard time) the cutoffs are KMIA 20:15, KHOU 21:15, KDEN 22:15 and KLAX/KSEA 23:15 UTC; run after the last one, never before. `forward_microstructure` now reports a future cutoff as `future_cutoff` and uses no book for it. Lowest is not production and remains out of the economic path. **2026-11-11 audit:** 110/110 books present, age ~75–78 s, 0 late/skipped; status `degraded` only for KDEN lowest `no_asks=1`. Policy capacity: KHOU highest 1,625.80 @72–73°F, KSEA highest 163.67 @70–71°F; KHOU lowest 6.66 @55°F or below, KMIA lowest 5.00 @65°F or below. Lowest is fresh but still too small to be an executable ladder.
- [x] Calibration: rolling window and clipping; beta evaluated (see next). `calibration_window` accepts dated pairs and excludes the target date; `--calibration-window-days=0` keeps the expanding window and positive values keep the last N days. Current-label ablation, 3-model ensemble lead 1: **n=6,704** expanding/365 d = Brier **0.7345/0.7341**, log loss 1.5709/1.5704, ECE 0.0032/0.0030, top-1 0.367/0.366. **n=6,164 common window** 0/180/365/730 d = Brier **0.7317/0.7318/0.7313/0.7317** (log loss 1.5319/1.5321/1.5313/1.5319). The earlier documented 0.7370 raw → 0.7238 calibrated was produced on older labels; the current raw rerun is 0.7398 → 0.7345, so cross-run numbers are not comparable. Within-run differences are not material, so the default remains expanding and it is **not adopted**. `calibrate_probabilities` already clips to `epsilon=1e-6` and renormalizes; tests cover it. `src/polyweather/models/calibrate.py`, `scripts/walk_forward.py`, `scripts/walk_forward_ensemble.py`.
- [x] Beta calibration with ridge logistic regression on `log(p)`/`-log(1-p)`, `--calibration beta`; common window 2025-03→2026-11, n=6,164: Brier 0.7190 vs isotonic 0.7189, log loss 1.5006 vs 1.5026, ECE 0.0069 vs 0.0037; no material improvement and worse ECE, **not adopted**. Over the full window it starts later (n=6,514 vs 6,704) because the fit returns `None` at the beginning; `src/polyweather/models/calibrate.py`, `scripts/walk_forward_ensemble.py`.
- [x] Online isotonic calibration without leakage (weekly refit); on individual models it does not improve Brier (GFS/ECMWF), but on the 3-model ensemble it did on the earlier labels: 0.7238 vs 0.7370 raw, n=6,704 (current-label rerun 0.7345 vs 0.7398; see the calibration-window item); monthly diagnostic: 2025-01 unstable (0.8044 vs 0.7750) with 500 pairs; corrected comparison on a fixed window 2025-03→12: 500=0.7214, 2,000=0.7214, 5,000=0.7213 (n=3,060); no material difference; default 500; 2026 not used in this comparison but already inspected in the global metrics; `src/polyweather/models/calibrate.py`.
- [ ] Model-market blend in logit; L2; temporal validation. **Partial:** `scripts/benchmark_closed.py --nowcast-cutoff 15 --blend-weights 0,0.25,0.5,0.75,1` blends the nowcast and the normalized last-trade market ladder in logit space and renormalizes. 157 events (2026-10-04→11-08, max price age 30): nowcast Brier 0.2010 / log loss 0.4704 / RPS 0.1410; weight 0.5 **0.1801 / 0.3753 / 0.1141**, ECE 0.0147, top-1 0.8854; market 0.2562 / 0.4598 / 0.1471. Temporal split (early < 2026-10-22, late ≥): weight 0.5 Brier 0.1807/0.1795 vs nowcast 0.2062/0.1968 and market 0.2430/0.2667; log loss 0.3449/0.3997 vs 0.4436/0.4919 and 0.4054/0.5036. **Walk-forward OOS** (weight chosen only from events strictly before each target date, min 30 prior, Brier objective; n=125): blend Brier **0.1811** / log loss **0.3832** / RPS **0.1187** vs **same targets** nowcast 0.1982 / 0.4675 / 0.1417 and market 0.2576 / 0.4715 / 0.1530; ECE 0.0137 vs 0.0193/0.0061, top-1 0.8880 vs 0.8560/0.8000; 0.5 selected in 113/125 and 0.25 in 12. **Stability:** `--blend-group station|month`; by station the blend beats nowcast and market on log loss/RPS in 5/5 and Brier in 3/5 (KDEN Brier 0.2385 vs nowcast 0.2103; KMIA 0.0868 vs 0.0831); monthly 2026-10 and 2026-11 beat both inputs on Brier/log loss/RPS. **Production path:** `predict_brackets --market-blend-weight W` blends the calibrated ladder with a complete fresh normalized last-price ladder (`latest_price`, all brackets, age ≤ `--market-price-max-age-seconds`) and renormalizes; missing/stale/non-positive prices produce `market_blend=skip:<reason>` and no blend. Default off; last-price OOS validation and executable costs are still missing. The calibrated variant (beta, shrinkage 0.5, blend 0.5) on the **same 176 signals** as the raw-blend in-sample pooled run gives Brier 0.1892 vs raw blend 0.1907, log loss 0.3931 vs 0.3991, RPS 0.1214 vs 0.1211, ECE 0.0137 vs 0.0158, top-1 0.8864 vs 0.8807; paired bootstrap vs raw blend includes zero for Brier/log loss/RPS (`[-0.0057,+0.0024]`, `[-0.0145,+0.0027]`, `[-0.0027,+0.0034]`), so calibration is not shown to add value. Exploratory (weights selected on this sample). **Decision rule:** promote only if the paired vs-raw-blend CI excludes zero for Brier and log loss and RPS is not clearly worse; otherwise this variant is inconclusive and is not tuned further. **Not adopted:** L1 normalized last trade, non-executable; no historical L2 or fees/spread, and 2026 is not blind.
- [x] Per-bracket probabilities normalized from the empirical distribution; sum 1 over complete ladders; open tails included.
- [x] Parametric one-sided 95% Wilson `p_lcb` and `edge_lcb` in baseline and ensemble inference (minimum per bracket across components); it is not a joint interval nor does it cover regime; calibration now retains and widens the bounds around the calibrated point, but coverage validation is missing.
- [x] Model registry + reproducible artifacts + `model_version`; migration `0010_model_registry.sql`; canonical JSON artifact with `artifact_sha256`; `scripts/build_baseline_artifact.py` registers baselines and `scripts/build_ensemble_artifact.py` registers bundles with referenced components; inference `--artifact|--ensemble-artifact` verifies model/family, lead, PIT cutoff and registered sha (and each bundle component). Champion/promotion and per-version metrics missing.
- [x] Persisted predictions with `as_of`, `data_cutoff`, `features_hash`; migration `0008_predictions.sql`, `0009_prediction_quote_timestamp.sql` and `0011_book_quote_timestamp_check.sql` (`NOT VALID` constraint to avoid rewriting 8 legacy `book` rows without a timestamp; it does apply to new rows), `prediction_runs`/`bracket_predictions`, `scripts/predict_brackets.py --persist`; KLAX 2026-11-10 smoke with 22 rows, cutoff 2026-11-09 and 8 `book` quotes with timestamp (Gamma fallback without timestamp, explicit NULL); freshness guard `--max-book-age-seconds=900`: an old book is persisted as `book_stale` without edge; Gamma without timestamp remains as a price reference and also generates no edge (run_id=12). `model_version` is stored per run; registry v0 completed with lead1/lead2 baselines and lead1/lead2 ensemble bundles; 15 forward runs registered (baseline 17/20/22-26; ensemble 27-32; refresh 33/34), 506 rows, targets 2026-11-10/11; the evaluator excludes by default 4 legacy v0 runs (1/6/9/12, 88 rows); no run has a fresh `book` quote.
- [x] Evaluator of persisted predictions against settled labels: `scripts/evaluate_predictions.py` verifies unit and complete ladder, last label per station/day/statistic, and reports Brier/log loss/ECE/calibration slope/top-1 plus 10-bin reliability in aggregate JSON; the market Brier uses only `book` quotes with non-null timestamp. Synthetic smoke run_id=21 (KLAX highest 2026-11-09, 11 brackets): Brier 0.0040, market Brier 0.0090, skill +0.5556; run deleted. Forward runs are already persisted, but their settled labels are missing (baseline 17/20/22-26; ensemble 27-32; refresh 33/34; targets 2026-11-10/11); the evaluator joins `model_versions` by default and excludes the legacy `residual-baseline-v0` (1/6/9/12) unless `--include-unregistered`.
- [x] Expansive walk-forward (train up to t-1; out-of-sample evaluation 2025-01-01→2026-11-09) with Brier, log loss, ECE, top-1, MAE and bias-MAE per station and pooled; `scripts/walk_forward.py`.
- [ ] Formal dev/val/test split; fixed dev 2025-03→12 implemented (`--eval-start`); 2026 is not a blind test because it was already inspected in the global metrics; forward test from 2026-11-10 and validation pending lock.
- [ ] Stability analysis: leads 1-6 measured (calibrated Brier 0.7238→0.8227, decreasing improvement); monthly measured (22/23 months improve with default 500, January unstable); lead 7 without common intersection; station validated 10/10 on the common window 2025-03→2026-11 (Brier delta −0.0004 to −0.0300). **Regime measured for the blend** with market-entropy terciles (`--blend-group regime`, q1=0.2419/q2=0.7425, n=42/42/41); the split is exploratory/post hoc (thresholds use all rows) with a date-cluster bootstrap (2,000 resamples). High: blend 0.4141/0.7867/0.2717 vs nowcast 0.4462/0.9092/0.3104 and market 0.4900/0.8744/0.3001; lower on all three, but Brier delta CI includes zero vs market [−0.1480,+0.0010] and nowcast [−0.0778,+0.0141]. Mid: blend 0.1313/0.3214/0.0855 vs nowcast 0.1298/0.3496/0.0946 and market 0.2874/0.5256/0.1616; beats market on all three and nowcast on log loss/RPS, but nowcast Brier is slightly lower (CI vs nowcast [−0.0282,+0.0296] includes zero). Low: blend 0.0035/0.0512/0.0025 vs nowcast 0.0245/0.1542/0.0240 and market 0.0011/0.0240/0.0007; beats nowcast but loses to market (Brier delta CI vs market [+0.0016,+0.0031]). **Production nowcast regime measured** (`--nowcast-group regime`, 157 events, market-entropy terciles q1=0.2365/q2=0.7784, n=53/52/52, date-cluster bootstrap): mid Brier 0.1299 vs market 0.2906 (delta CI [−0.2541,−0.0657]); high 0.4525 vs 0.4818 (CI [−0.1223,+0.0627]) but log loss 0.9170 vs 0.8440 and RPS 0.3080 vs 0.2827; low 0.0241 vs 0.0010 (CI [+0.0192,+0.0275]). The edge is concentrated in mid entropy and is not uniform. Forward stability remains missing.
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

**G2 status 2026-11-10: not approved.** With 159 nowcast events (2026-10-04→11-08, cutoff 15, lag 900 s): RPS 0.1410 vs market 0.1455; Brier 0.2023 vs 0.2604; log loss 0.4707 vs 0.4677; ECE 0.0205 vs market 0.0092; calibration slope 1.443 (outside 0.85–1.15). Baseline: RPS 0.7106 vs market 0.3663, log loss 1.7392 vs 1.0558, ECE 0.0187 vs 0.0159, slope 1.065. CRPS against the raw ensemble and a multi-event forward L2 sample missing; the first highest-only forward snapshot is measured for 2026-11-10. **Pure inference latency** (`scripts/benchmark_latency.py`, 2,000 iterations, 7 brackets): p50 0.062 ms, p95 **0.093 ms**, p99 0.116 ms, pass <500 ms; it does not include DB/network/process, so it does not close the end-to-end criterion. `--economic-sweep` is a sensitivity diagnostic with a single YES per event, not an edge validation.

**If it fails:** do not pass to economic backtest; simplify the model, improve labels or change the hypothesis. A model that merely ties the market does not justify takers; it may serve makers.

## Phase 3 — Backtest and Strategy

**Objective:** demonstrate (or refute) that the edge survives fees, spread, slippage and risk.

### Tasks

- [x] Nautilus entry-fill/settlement harness v0: `src/polyweather/execution/nautilus_backtest.py` loads a `BinaryOption`, executes a single IOC BUY at the first quote at/after `entry_ts_ns`, uses the native `PolymarketFeeModel`, `run_plan_backtest` consumes a shared `OrderPlan` without reinterpreting limit/quantity and, if `settlement_price` (0/1) is passed, injects `InstrumentClose(CONTRACT_EXPIRED)`; the engine settles by its own expiration order and `account_pnl` comes from the cash ledger. Verified: buy 10 @0.50 → fee 0.125; settlement 1 → +4.875; settlement 0 → −5.125 (`tests/test_nautilus_backtest.py`, CLI `scripts/backtest_nautilus.py`). **It is not yet a multi-event historical backtest**: quotes are caller input and there is no L2/latency/slippage.
- [x] Replay of real forward quotes: `PostgresStore.quote_window` returns one executable top-of-book per timestamp in `[start,end)` (last `quote_id` if duplicated; discards nulls, crossings and non-positive sizes), `execution/replay.py` converts to `Quote` with integer ns and `scripts/replay_quotes_nautilus.py` runs the harness without settlement or with settlement 0/1. Real smoke: 39 quotes in 12 s from one token; with 10 shares and limit 0.99 the fill was **5 @ 0.64, fee 0.0576** because the top size was 5, not 10. This exposes L1 capacity; **there is no L2 depth walk** or latency/slippage.
- [x] Paper fill L2 v0.4: `paper_fill_asks` walks asks, fee per level, shares/fill/notional/capacity; `plan_buy_order` (`src/polyweather/execution/strategy.py`) is the only strategy→order path (limit `min(0.999, p_lcb)` rounded to tick, quantity capped by `max_depth_fraction` default 10% of visible depth and by depth within `max_impact_ticks` default 2 of mid, minimum depth, `expected_edge`) and `execute_paper` consumes the same `OrderIntent`; the gate requires net edge ≥ `min_edge` before marking BUY or sending to live; `shadow_fills.py` crosses a persisted run with the full book saved at `as_of`, requires freshness, a **two-sided uncrossed** book and `accepting_orders=true`/`closed=false` at `book_observed_at`, and uses the shared plan (`logic_version=4`); one-sided/crossed/closed books are rejected (optionally wide spread via `--max-spread-cents`); by default it evaluates only `highest` (observed `lowest` books have asks 0.001 and are not executable), groups by event and keeps only the best `net_edge` (rest `DUPLICATE_EVENT`). `--persist` is idempotent by `(run_id,prediction_id,config_hash)` in `shadow_decisions`; `settle_shadow.py` settles against `settlement_labels` and computes P&L only from BUY, but **only if the group has exactly one winning bracket**; 0 or >1 are skipped as incomplete/overlapping. `shadow_cycle.py` orchestrates recent labels (window ending on the last complete day per station), `daily_refresh --build-only`, collector for **each target in the horizon**, `daily_refresh --force` after the books, highest fills per target and settlement; `--dry-run` does not touch network/DB. Synthetic smoke: two KLAX brackets, fills 0.06/0.08, one BUY and one duplicate; persist 2 and rerun 0; label 85°F → P&L 46.859 and duplicate without P&L; overlapping synthetic group → `invalid_groups=1`, no P&L. Forward smoke run 53: 55 highest brackets, 2 NO_EDGE, 0 BUY. 2026-11-11 nowcast audit (runs 327–331, 110 rows): 85 `one_sided_book` rejected, 25 `no_fill`, 0 BUY; the earlier run-328 100-share @0.001 “BUY” was a one-sided phantom. It does not place orders. Missing cron/deployment, more forward days and outcome calibration.
- [x] Risk gate/preflight v0: `RiskLimits`/`RiskState`/`evaluate_order` approve, reduce or reject an `OrderPlan` by edge, minimum size, exposure per order/event/station/total and maximum open events; `preflight_orders.py` consumes the shared plan and emits approved intents against saved books or `--live-books`, without signing or sending; tick/min size come from the market metadata and if they are missing the row is skipped. Connecting real positions/fills and the CLOB execution adapter is missing.
- [x] Real L2 replay in Nautilus: `run_l2_entry_backtest` rebuilds each `book_snapshots` snapshot as `OrderBookDeltas` (clear + add) and lets the matching engine walk depth; `PostgresStore.book_window` returns the range's snapshots and `scripts/replay_l2_nautilus.py` allows comparison against the paper fill. Verified with 35 real snapshots from one token and with the exact snapshot of a 100-share shadow BUY decision: Nautilus gave **100 @ 0.10344** (4 fills: 25@0.09 / 25@0.10 / 40.6@0.11 / 9.4@0.12), equal to the paper `fill_average_price`; Nautilus fee 0.46323 vs paper 0.463244 due to per-level rounding. It is still a replay of recent snapshots, not a multi-event historical backtest.
- [x] Multi-event replay in Nautilus: `scripts/benchmark_closed.py --nautilus` rebuilds a synthetic L1 quote from the conservative fill (`last-trade + spread`, without historical L2), executes each selected trade in the engine and settles with the resolved outcome. 2026-11-02→08, 35 events, 30 min freshness, +5¢, fee 5%, lag 900 s: baseline 28 trades / 0 wins / −15.0879 pUSD with 5 shares, nowcast@15 10 trades / 8 wins / **+9.1165 pUSD**; engine P&L matches paper (`max_abs_diff` 0.000005). The 06:00 baseline loses all trades in this sample; it is not edge. Historical L2, latency and multi-event with executable data missing.
- [x] Shadow L2 reconciliation: `scripts/reconcile_shadow_l2.py` rebuilds the plan limit from `probability_lcb` + tick and repeats each BUY decision against the exact `book_observed_at` book. 3/3 BUYs reconciled without share or average price differences; Nautilus fee ≤ 0.000014 pUSD below paper; 0 skipped. It is the first direct measurement of fill model error, but with only 3 decisions and no latency.
- [ ] Fill model: L2 walk; without L2, conservative spread/slippage; probabilistic maker fill. **Partial:** the L2 walk is validated in the Nautilus harness, in `paper_fill_asks` and in 3 reconciled BUYs; the strategy's fill/latency/slippage model, more decisions and historical L2 data are missing.
- [ ] Strategy: fair value, net edge, `p_lcb`, sizing, caps; require edge > fee + slippage + margin and do not count rebate as base edge.
- [x] Kelly sizing v0: `kelly_fraction` uses `f*=(p_lcb-c)/(1-c)` with mean cost + fee; `size_order` converts `B·λ·f*·m_t` to shares with cap and minimum; `preflight_orders` does a probe, replans to the final size and lets the risk gate cut it. `--sizing fixed` keeps the baseline. Calibrating the dynamic multiplier is missing.
- [x] Risk manager v0 (paper): `RiskLimits` includes daily loss and drawdown; `RiskState` includes `realized_pnl_today`, `drawdown_fraction` and `halted`; `evaluate_order` rejects with `daily_loss_limit`/`drawdown_limit`/`halted`. `execution/portfolio.py` builds the portfolio from open shadow BUYs and settled P&L with a PIT cut (`run.as_of` or `now` with `--live-books`); `preflight --shadow-state` uses it and excludes the current run. Integrating live positions/fills, regional correlation and multiplier calibration is missing.
- [ ] Live risk manager: reconciled positions/fills, marked equity drawdown, per-region/correlation limits, operational kill switch and runbook.
- [ ] Maker vs taker: ablations; 1m/5m/1h markouts. **Partial:** `scripts/markout_report.py` adds read-only 1/5/60m shadow-fill markouts (gross mid, net executable bid after fee, missing-quote counts) and now reports **entry slippage** vs `best_ask` plus a `swept_entry` flag; the 2026-11-10 KSEA decision 142 was a 100-share ladder sweep (best ask 0.44 → average 0.65935), so it must be labeled rather than treated as a top-of-book taker fill. `scripts/execution_style_report.py` adds a paired **maker/taker** ablation on the same books and absolute exit: taker walks the ask ladder with a fee per level; maker rests at the best bid with **maker fee 0**, fills on a quote cross or SELL trades, and does **not** credit the 25% rebate. Smoke 2026-11-10→11, 5 shares, 1/5/60 m: 5,011 selected books (4,903 observable) / 81 tokens; at 60 m taker 2,887 markouts at −3,619 bps mean; maker 657 fills (13.1%) at −2,054 bps; paired 596, maker − taker +1,520 bps. At 1 m/5 m taker marks −3,158/−3,590 bps and maker fills 17/82 (0.3%/1.6%) at −2,289/−2,007 bps; the same mechanical bid-vs-ask gap dominates all horizons (positive delta rate 100% is mechanical: bid entry vs ask entry, same exit). Queue position is not modeled, so the maker fill rate is an upper bound; venue-realized fill rate is still missing. |
- [ ] Benchmark: mid, executable, climatology, ensemble, NBM.
- [ ] Walk-forward with costs.
- [x] Capital-constrained walk-forward harness: `benchmark_closed.py --economic-walk-forward` compounds the selected trades chronologically with a start-of-day bankroll, equal-weight allocation across that date's selected stations, and costs already embedded in each `Trade`. Unconstrained 2026-11-02→08, bankroll 1,000, `daily_fraction=0.1`: baseline final 478.2969 (P&L −521.7031, DD 521.7031, DD 52.17%, 34 trades / 0 wins); nowcast final 1,764.1489 (P&L +764.1489, DD 190.3039, DD 10.00%, 10 trades / 8 wins). The paths are portfolio-level: the baseline spreads the daily budget across ~4.9 stations/day and the nowcast across ~1.4, so the return gap is partly exposure concentration, not per-trade edge. This is a capital-path harness, not a multi-week validation; with 7 traded dates `sharpe=nan` (minimum 30), and line 220 remains open.
- [x] Sequential risk halts: `--walk-forward-max-daily-loss` and `--walk-forward-max-drawdown` stop the simulation after a settled day breaches the fraction, before the next date; they are not intraday checks. `max_daily_loss_fraction` uses the settled daily return, while `max_drawdown_fraction` uses peak-to-current equity. A run with daily 0.10 and drawdown 0.20 halted baseline after day 1 at 900.0000 and nowcast after day 6 at 1,712.7348, both with `daily_loss_limit` (the drawdown gate did not bind). A separate drawdown-only run (0.05, no daily limit) halted baseline after day 1 and nowcast after day 6, both with `drawdown_limit`, confirming the option end-to-end.
- [x] Capital-path stress proxies: `--economic-stress` perturbs the selected rows and calls the same `walk_forward_bankroll`; it is not a second simulator. These are **six perturbations across four proxy families** (stale/API: `drop_latest_date`, `api_gap`; forecast-bust: `invert_outcomes`; cost: `fee_plus_50`; capacity/liquidity: `fill_minus_30`, `halve_budget`), plus the base run. This does not close the separate forecast/stale/API/DST/corrections/liquidity matrix in line 226. 2026-11-02→08 unconstrained: base baseline 478.2969 / nowcast 1,764.1489; `drop_latest_date` 531.4410 / 1,712.7348; `api_gap` 531.4410 / 1,678.1682; `invert_outcomes` 832,572.4443 / 632.3911; `halve_budget` 698.3373 / 1,353.7340. The baseline API-gap final matches drop-latest only because every baseline day loses the same 10%; the nowcast differs (1,678.1682 vs 1,712.7348), which proves the middle-date removal is distinct. The baseline inversion is an **all-34-wins arithmetic upper bound** (83,157% ROI), not plausible; the nowcast inversion at 632.3911 is the useful downside stress.
- [x] Stale-quote scenario inside `--economic-stress`: `EconomicRow` carries `price_age_min`, and the scenario drops selected rows with age above `--max-price-age-min / 2` before calling `walk_forward_bankroll`; it does not perturb outcomes or capital. 2026-11-02→08 with a 30-minute gate (threshold 15): baseline dropped 0, final 478.2969 (34 trades / 0 wins); nowcast dropped 1, 9 trades / 7 wins, final 1,767.9288 (base 10 / 8, 1,764.1489). This is a data-path filter, not full scenario coverage; the matrix in line 226 remains open.
- [x] Block bootstrap CI for economic P&L: `benchmark_closed.py --economic` now reports `max_drawdown` from a daily P&L series (same-date trades are summed before accumulating, so station order cannot change it) and a date-cluster percentile bootstrap (`--bootstrap-seed`, 2,000 resamples), resampling target dates rather than correlated brackets. 2026-11-02→08, 35 events, 15:00, lag 900 s, 30 min freshness, +5¢, fee 5%: baseline 34 trades, 0 wins, −2.4884 pUSD, max DD 2.4884, CI seed 20261111 [−2.7898,−2.1452], seed 7 [−2.7903,−2.1553]; nowcast 10 trades, 8 wins, +2.4305 pUSD, max DD 0.7399, CI seed 20261111 [−0.5066,+4.9146], seed 7 [−0.5750,+4.8568]. **Both nowcast CIs include zero and are seed-sensitive over only 7 dates.** This closes the CI sub-item only; line 220 remains open and this is a narrow in-sample diagnostic, not executable edge.
- [ ] Stress tests: forecast bust, stale, API, DST, corrections, liquidity.
- [ ] Capacity: volume/depth; market impact.
- [x] Gate G3 cost sensitivity: `--economic-stress` adds `fee_plus_50` and `fill_minus_30`; `walk_forward_bankroll` accepts `fill_fraction`. 2026-11-02→08, +5¢, fee 5%, 900 s lag: nowcast base 1,255.1221, fee+50% 1,243.7585, fill−30% 1,176.3635. The baseline is unchanged at 478.2969 because its 28 selected trades lose (`P&L=-cost`, so fee changes shares, not the allocated loss). This does not simulate venue partial fills or impact.
- [x] Machine-readable G3 report: `benchmark_closed.py --report-json PATH` writes `schema_version=1` with window/config, model metrics, G2 RPS/ECE/slope, economic hit/selection rates and P&L CI, walk-forward, stress scenarios, stale-quote results, caveats, and optional Nautilus replay results. Baseline-only runs write `nowcast: null`; a missing nowcast after `--nowcast-cutoff` writes the baseline report before returning. Verified 2026-11-02→08 with `--price-lag-sec 900`: baseline 28 trades, final 478.2969; nowcast 10 trades / 8 wins, final 1,255.1221. Baseline-only 2026-11-08 writes `nowcast: null`.
- [ ] Report: P&L, DD, Sharpe, hit rate, fill rate, fee sensitivity. **Partial:** the JSON report includes P&L, DD, Sharpe, hit/selection rates, G2, and fee/fill sensitivities; `scripts/markout_report.py` adds 1/5/60m post-fill markouts and `scripts/execution_style_report.py` adds a paired maker/taker ablation, so venue fill rate is still missing.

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
- [x] Local daily scheduler: configurable UTC wait (default 12:00), advisory lock, `shadow_cycle` subprocess, catch-up of one missed run on start, idempotent skip by success date or by today's ensemble shadow decisions (`--force` overrides it) and `ok/error` state in `data_health`; `--once` for cron and daemon mode. It does not implement blind retries; alerts come from `polyweather-health.timer`.
- [x] Intraday nowcast scheduler: `scripts/nowcast_intraday.py` runs every 10 min, only stations within the local window of 15:00 + 6 h, requires a PIT nowcast artifact with cutoff 15, persists the run and its shadow fills, is idempotent per station/target/version and uses an advisory lock; systemd timer included. Smoke with `--dry-run` and one KMIA inference without persisting; the first real run at 15:00 local and forward validation missing.
- [x] Local healthcheck: `scripts/healthcheck.py` evaluates real age per source (`now - last_ts`) with documented thresholds, distinguishes `critical`/`warning`, supports `--json`, `--strict`, `--max-age` overrides and webhook alerts with dedupe/cooldown/recovery; tests in `tests/test_ops_health.py` and `tests/test_ops_alerts.py`. It does not contact venues.
- [x] Local collector loop: `scripts/collector_loop.py` with 240 s/60 s/6 h intervals, fixed cadence, advisory lock and `--once`; DSN only via `DATABASE_URL` in the subprocess environment, no credentials in argv/logs; real smoke 110 books (55 highest + 55 lowest), 129 METAR and 10 forecast runs, healthcheck without criticals. Deployed as `polyweather-collector.service` (systemd user) with restart.
- [x] Unified automation control plane: `polyweather.target` groups Postgres, collector, WSS, daily shadow scheduler and all timers; every unit is `PartOf` the target, and `make status`/`make stop`/`make restart` operate the whole paper/shadow stack. Promotion/rollback and live execution remain explicit human gates.
- [x] Webhook alerts: `src/polyweather/ops/alerts.py` with Slack/Discord payload, dedupe per source/severity, 900 s cooldown, single recovery and `.runtime/health_alert.json` state; synthetic `database:critical` alert if Postgres does not respond; `polyweather-health.timer` every 5 min. Incident runbook and tests with the user's real webhook missing.
- [x] Shadow report: `scripts/shadow_report.py` keeps one BUY per event (realized first, then earliest), separates BUY/settled/unresolved, computes cost, fees, P&L, ROI and win rate per station/date and mean net edge; smoke 2026-11-11→13: 7 decisions (3 BUY, 3 `NO_EDGE`, 1 `DUPLICATE_EVENT`), 2 settled BUYs, 2 unresolved. Using it in the daily cycle and comparing against the backtest missing.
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
- [x] Drift detection v0 and risk multiplier. **Partial:** `src/polyweather/models/drift.py` compares recent residuals vs a reference per station/model/lead; it requires a MAE ratio and absolute delta and only counts bias worsening; `scripts/drift_report.py` reports `ok/warning/drift/insufficient` with multipliers 1.0/0.5/0.0/0.0 (insufficient fail-closed, configurable). Smoke 2026-09-01→11-09: 200 scopes (166 ok), 34 warning/drift. The multiplier is already consumed with `preflight_orders --drift-json` (exact scope; `ensemble` requires all three members and takes the minimum; absent scope pauses; reports with `complete=false` or non-PIT/stale `end` are rejected). Known gap: the production `nowcast@15` model has no drift scope (10 runs over two dates, so every station/lead scope is below `min_samples=5`), so `--drift-latest` fails closed if a nowcast run is passed to preflight; `nowcast_intraday` writes shadow fills directly and does not call preflight today, so this is a coverage gap, not a change to that paper path. No base-model proxy is used, and `preflight_orders` reports `drift_scope_missing` in `drift_paused_reasons`. Migration 0019 adds `settlement_labels.revision`; `record_label` preserves corrections and `load_residual_points(label_as_of=...)` picks the current revision. `--persist` stores idempotent snapshots in `drift_reports`/`drift_scopes` and `polyweather-drift.timer` generates them daily. `preflight --drift-latest` consumes the latest PIT snapshot from the DB and `data_health.drift_snapshot` monitors the job. `drift_backtest.py` separates `pit` mode (filters `computed_at <= label_as_of` per cutoff) and `retrospective`. The retrospective smoke shows warning/drift with future absolute MAE greater than `ok`, but it is not PIT: historical labels were backfilled on 2026-11-10, so the strict mode has no sample. Prospective validation with live-captured labels and automating the chain to the executor remain (today preflight is still an explicit dry-run).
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

- [ ] Temporal split; blind test only forward from 2026-11-10 (the 2026 history was already inspected; do not reuse it as a test). **Partial:** `evaluate_predictions.py --forward-only` applies the guard, rejects snapshots after 15:00 local + 15 min and deduplicates by `(model_version,target,lead,station)` keeping the last eligible one (`--all-runs`/`--no-decision-cutoff` audit duplicates); `build_forward_lock.py` freezes versions/SHAs and `--forward-lock` verifies them; `docs/FORWARD_LOCK.md` records the rule and the SHA. **First two targets scored:** 2026-11-10→11, 220 brackets, primary Brier 0.0187, log loss 0.0710, ECE 0.0149, calibration slope 0.8320, top-1 0.900; 40 market brackets, model Brier 0.0707 vs market 0.0618, skill -0.1433. 2026-11-11 alone: Brier 0.0185, slope 0.7851; 25 market brackets model 0.0440 vs market 0.0414, skill -0.0622. Ensemble refresh 2026-11-11: 110 brackets Brier 0.0662; 64 market brackets model 0.0980 vs market 0.1058, skill +0.0746. The scorer now also emits 10-bin reliability. Sufficient forward sample still missing.
- [ ] Baselines; not just "model vs model".
- [ ] Out-of-sample calibration. **Partial:** walk-forward and closed-market benchmarks report calibration slope/ECE; `evaluate_predictions --aggregate` now reports the forward slope and reliability bins. The historical G2 slope (1.443 over 159 nowcast events) still fails 0.85–1.15; no calibration layer is promoted. A pre-holdout artifact path now exists: `walk_forward_ensemble --artifact-out` refuses `--end >= 2026-11-10`, and `predict_brackets --calibration-artifact` verifies family/lead/base_models/SHA and applies it; the 3-model lead-1 isotonic artifact (80,560 pairs, cutoff 2026-11-08) improves historical Brier 0.7449→0.7398 and ECE 0.0175→0.0023, but it is inspected history, not promotion evidence. Forward holdout remains unfitted. A market-ladder artifact now exists for the nowcast route: `benchmark_closed --calibration-artifact-out --kinds highest` fits on closed `catalog.brackets` (1,936 pairs, cutoff 2026-11-08, SHA `b726b6c69559…`, `kinds=["highest"]`) and `predict_brackets --nowcast-artifact --calibration-artifact` applies it only to highest, skipping lowest; the benchmark source is in-sample. **OOS diagnostic** (`--nowcast-calibration-walk-forward`, 26 refits, n=176): isotonic Brier 0.2134→0.2337, log loss 0.4949→0.8436, RPS 0.1482→0.1591, ECE 0.0196→0.0099, top-1 0.8580 (worse); beta Brier 0.2134→0.2143, log loss 0.4949→0.4814, RPS 0.1482→0.1475, ECE 0.0196→0.0087, slope 1.4259→1.0193, top-1 0.8580. Beta improves log loss/RPS/ECE/slope but every delta CI includes zero and Brier does not improve. A fixed shrinkage of 0.5 was chosen on the same 176-event sample; its CI is selection-biased and exploratory. Nested prior-only selection (Brier objective, min 30 prior events) gives Brier 0.2132, log loss 0.4877, RPS 0.1467, ECE 0.0163, slope 1.2788; every delta CI includes zero, with selected weights `0.00:11,0.25:16,0.50:8,1.00:1`. It is **not promoted**; `calibration-beta-nowcast-market-2026-11-08-highest` (no shrinkage) and `...-highest-s050` (`shrinkage=0.50`) are exploratory forward-shadow candidates. The ensemble market-ladder artifact and a calibration layer that beats the raw model OOS are still missing.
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
