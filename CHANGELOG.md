# Changelog

All notable changes to PolyWeather are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Application releases are independent of model artifact versions such as
`nowcast-gfs-15h-2026-11-09`; both are recorded in release notes when a release
changes the forward lock.

## [0.3.0] - Unreleased

### Changed

- Cut over from the research system to the observation-driven trading engine
  (`scripts/engine.py`): empirical remaining-rise model with Wilson bounds,
  ¼-Kelly sizing with per-order, per-event and total caps, a daily loss limit,
  fair-value and take-profit exits, and settlement from the Polymarket
  resolution. Paper is the default; live needs `ENGINE_MODE=live`,
  `ENGINE_LIVE_CONFIRM` and wallet credentials (`live` extra:
  `polymarket-client`). The halt file is `make halt` / `make resume`.
- Deployment (Docker supervisord/crontab, systemd) now runs engine, WSS, admin,
  health, IEM backfill, prune and backup only.
- The healthcheck checks METAR freshness per tracked station, WSS quotes and
  `engine_cycles` per mode.

### Removed

- Forecast, nowcast, calibration, model registry, drift, challenger,
  shadow/paper research pipeline, labels, Data API and REST book/price
  collectors, together with their scripts, tests, docs and systemd units.
  Migration `0035_drop_research.sql` drops their tables.

## [Unreleased]

### Added

- Forward evaluator run records now include `station_id`. The epoch 2
  breakdown (2026-11-14→21, 194 market brackets) shows only KLAX (+0.4375) and
  KMIA (+0.0442) beat the market; KHOU (−0.4688), KSEA (−0.5091) and KDEN
  (−0.5909) do not, so G2 station stability fails. This is diagnostic and does
  not justify selecting stations on the forward test.
- The admin console can be served remotely over HTTPS through the Caddy `web`
  service (`docker/Caddyfile`). Caddy obtains and renews a Let's Encrypt
  certificate for `5-189-164-189.sslip.io`, while the admin host port remains
  loopback-only; Compose sets `ADMIN_COOKIE_SECURE=1`.
- The WSS collector now subscribes to L2 book deltas, persists append-only
  `wss_book_updates` rows per token, and records a `wss_book` `data_health`
  heartbeat from the latest delta. New rows carry `is_snapshot` (true for a
  full book reset, false for a delta; legacy rows are NULL; migration `0025`)
  and the normalized `levels` JSONB array (`action`, `side`, `price`, `size`,
  `order_id`; legacy NULL; migration `0026`). Raw L2 retention is 30 h:
  `scripts/prune_wss_book_updates.py` defaults to dry-run and deletes in
  batches only with `--apply`; the host timer or the container scheduler runs
  it every 6 h. Retention is by `received_at`, the same clock as G1 liveness,
  with index `0027`.
  Raw WSS rows are not a self-contained book: any
  replay must require a WSS snapshot anchor and fail closed otherwise. No REST
  seeding is used: REST is a separate polling path, while the WSS snapshot is
  the authoritative anchor. `src/polyweather/ops/wss_book.py` and
  `scripts/wss_l2_replay.py` replay only from a native WSS snapshot, treat
  venue deltas as price-level updates (`order_id=0`), and fail closed when the
  anchor is absent. The new read-only
  `scripts/wss_book_gap_report.py` computes per-token event/reception gaps.
  The report defaults to the full window; `--live-only` filters markets that
  are currently closed or not accepting orders, but does not use scheduled
  `end_date` as a proxy for market state. `--min-quote-updates` restricts the
  gap to tokens with recent quote activity. 1 h all-market sample
  (>=100 book updates): 305,251 rows / 220 tokens, p95 6.13 s, max 992 s.
  Quote-active sample (>=100 quotes and book updates): 40 tokens,
  p95 2.43 s, max 483 s. The gate now restricts `live_book_gap` to
  quote-active tokens, requires coverage of every such token, and reports the
  per-token max as informational; `wss_book_global_gap` is a separate
  informational connection diagnostic. A 1 h probe on the new definitions:
  quote-active p95 1.67 s, max 477.65 s (informational), coverage 35/35;
  global p95 0.04 s / max 2.78 s. `live_book_gap` was still blocked pending the
  full 24 h measurement; the 2026-11-18 audit later passed it.
- Gate G1 now separates `quote_gap` (global `quote_ticks`) from
  `live_book_gap` (per-token `wss_book_updates` over quote-active tokens with
  full coverage) and reports `wss_book_global_gap` as an informational
  diagnostic. `live_book_gap` is `blocked` until 24 h of WSS deltas exist.
- The first active forward epoch was audited and scored for target 2026-11-14:
  24 ladders, 0 invalid, no late/snapshot runs. The locked nowcast primary
  scored Brier 0.00200 / ECE 0.0172 / top-1 1.000 on n=110, but its
  near-separated slope 13.16 fails G2; the secondary ensemble scored Brier
  0.07368 and market skill −0.0949. The headline Brier is not a market win:
  the primary is 0.00361 vs 0.0341 on 22 market rows; the secondary is
  0.10578 vs 0.09661 on 52 rows. Exploratory one-day result; no promotion.
- The daily schedule now runs the calibration A/B at 09:25 and 13:25 UTC,
  after the label backfills, and writes `artifacts/calibration_ab/<date>.json`
  for the latest completed local target. The report is read-only and never
  promotes calibration; the candidate remains subject to the explicit gate.
- Shadow fills now report `no_fill_reasons` in both the summary and the JSON
  artifact, separating `max_edge_below_min`, `ask_above_limit`,
  `depth_below_min`, `no_asks`, `limit_nonpositive` and `fill_below_min`.
  `plan_buy_order` exposes the first rejection reason through an optional
  `rejection_reasons` list; fill decisions are unchanged. This makes clear that
  most one-sided-book rows never reach the fill walk, while low-probability
  brackets are rejected before it.
- The daily shadow scheduler now persists an `ensemble+calibration` candidate
  prediction run alongside the uncalibrated ensemble run. The pass uses the
  latest pre-epoch calibration artifact, never creates shadow fills, and is
  failure-isolated after primary fills/settlement. This provides a forward
  sample for calibration A/B evaluation without promoting calibration into the
  locked track.
- A new read-only `scripts/calibration_ab.py` pairs the latest eligible
  uncalibrated and calibrated predictions for the same target, lead, station,
  statistic, event and bracket. It reports Brier/log-loss deltas with a
  deterministic cluster bootstrap over complete ladders, so the candidate
  track can be evaluated without promoting it.

### Changed

- New forward epoch 3 (`docs/forward-lock-2026-12-06.json`, SHA `4cf8bf5e514e…`)
  freezing the 2026-12-04 nowcast@15 and ensemble artifacts. Epoch 2 lost its
  2026-11-14→2026-12-01 predictions with the 2026-12-01 database volume, which
  left 180 unrecoverable `MISSING_PAIR` rows in `forward_audit`. Scripts,
  systemd units and docs now default to the new manifest; G2 evidence restarts
  at 2026-12-06.
- The systemd `polyweather-backup.timer` is the only backup producer. The
  compose `backup` loop moved behind the `loop-backup` profile, so `up -d` no
  longer starts a second producer that duplicated dumps and raced on
  `data_health.db_backup`. Docker hosts enable the timer alone with
  `systemctl --user enable --now polyweather-backup.timer`.
- Compose no longer falls back to a built-in Postgres password. `POSTGRES_PASSWORD`
  is required in `.env`; `docker compose` fails with a clear error when it is missing.
  The app `DATABASE_URL` is built from `POSTGRES_*` unless `DOCKER_DATABASE_URL` is set.
  Deployments must add `POSTGRES_PASSWORD` to `.env` before `make up`.
- Dropped the redundant descending `(token_id, observed_at DESC)` indexes on
  `quote_ticks` and `wss_book_updates` (migration `0029`). The unique
  token/time keys cover the same ordered scans, and removing the duplicates
  freed about 9 GB while reducing insert cost.
- Bounded raw tick retention to **8 days** for `quote_ticks` and **30 h** for
  `wss_book_updates` (down from 14 days and 36 h). The 30 h floor keeps the
  24 h G1 window with margin; the 8-day quote floor keeps the 7-day markout
  report complete. Predictions, labels, book snapshots,
  `price_history` and aggregates are preserved; a BRIN index on
  `quote_ticks.received_at` (migration `0028`) keeps the cutoff scan cheap.
- Gate G1 now passes the documented evidence gate. The 2026-11-18 audit
  covered 3,048/3,048 active markets, quote-gap p95 0.18 s, WSS book coverage
  137/137 quote-active tokens, METAR p95 62.2 min, 4,924,847 price points with
  no gaps > 1 day, 180/180 labels, zero leakage violations, and a deterministic
  replay match. Redis/lake and broader historical event/price depth remain
  phase-1 work, not G1 criteria. G1 does not prove V2 liquidity: current V2
  markets have no quote ticks or two-sided top of book, so V1 remains the
  execution fallback.
- Recorded the 2026-11-14→21 forward G2 check: the locked primary nowcast
  scores Brier 0.0186, log loss 0.0663, ECE 0.0075, slope 0.900 and top-1
  0.875 over 880 brackets. On 194 fresh-book brackets it scores 0.06695 vs
  market 0.05228 (skill −0.2807), so the market criterion still fails; G2
  remains open. The 2026-11-22 target is not yet due and is excluded.

### Fixed

- `scripts/forward_score.py` now keeps the last successful
  `artifacts/forward/latest.json` and writes a degraded run to
  `artifacts/forward/latest.degraded.json`, while still recording degraded
  `data_health`. A scheduler tick before new labels exist can no longer
  overwrite the valid gate snapshot.
- The WSS collector now loads Polymarket instruments by condition/token ID
  instead of event slug. Gamma's v2 event and market slug endpoints currently
  return empty, and the slug path emitted `No markets found in event slug`
  warnings. Loading by ID removed those warnings and accepted all 264 selected
  subscriptions; the same run flushed quotes and L2 updates for the active set.
  Current v2 books are empty, so no v2 ticks were expected and none appeared.
  This proves the subscription path, not v2 liquidity.
- Gate G1's METAR freshness check now allows a 5-minute publication tolerance
  on the 60-minute routine cadence (p95 < 65 min). The previous strict `< 60`
  bound failed a healthy hourly feed (KLAX p95 60.5 min); the report records the
  threshold and tolerance explicitly.
- The admin login rate limit now keys on the real client behind Caddy. Uvicorn
  trusts `X-Forwarded-For` only from Caddy's pinned `172.20.0.4`; Caddy overwrites
  the header with the remote host. Five failures from one client no longer block
  every remote login.
- `daily_refresh` now resolves explicit calibration artifact paths through
  `ARTIFACTS_DIR`, so a host-registered path such as
  `/home/PolyWeather/artifacts/...` works inside the container instead of
  failing before prediction.
- Calibration candidate reruns now require coverage of the latest uncalibrated
  run's station/statistic keys. The previous existence-only check let a partial
  manual candidate run (for example, one station) suppress every later daily
  candidate pass for the same target and lead.
- An invalid or missing forward-lock manifest now records
  `data_health.forward_audit=degraded` before the audit exits. Previously the
  service failed before writing health, so the last `ok` state could mask a
  broken active epoch until the freshness threshold expired.
- `forward_score` no longer requires a target before the active epoch start.
  Before the first new-epoch settlement it records `ok` with `required_target:
  null`; previously it would have demanded 2026-11-13 labels and marked the new
  epoch degraded. `daily_refresh --calibration-latest` now bounds calibration
  selection by the active epoch start instead of a hard-coded date.
- The Docker image now includes every `docs/forward-lock*.json` manifest. Without
  it the container's scheduled `forward_score` and `audit_forward_predictions`
  jobs exited with `FileNotFoundError`, so forward scoring was silently degraded
  and the forward audit never recorded health. The lock remains excluded from
  the rest of the image.
- Login now verifies the session with `/auth/me` before navigating. If the browser
  drops the session cookie, the form stays on the login page with an actionable
  cookie error instead of silently looping back. API requests log method, path
  and status (never bodies or query strings) to make the next attempt diagnosable.
- Admin requests now abort after 15 seconds instead of waiting forever. A stalled
  `/auth/me` shows a "Console unavailable" card with Retry; a stalled login
  re-enables the form and reports the timeout. This covers dead keep-alive
  connections after a container restart.
- Admin now recovers from a stale post-deploy tab: a missing hashed route chunk
  triggers one reload against the new index, guarded by a 30-second timestamp so
  a persistent 404 falls through to the route error page instead of looping.

### Added

- `scripts/forward_epoch.py` registers a new pre-outcome holdout epoch from
  registry-verified artifacts. It refuses to write if any settled label exists on
  or after `--start`, if a `data_cutoff` is not before the start, or if an
  artifact SHA does not match. The active 2026-11-14 epoch
  (`docs/forward-lock-2026-11-14.json`) restores forward coverage after the
  permanent 2026-11-13 gap in epoch 1; the old manifest is archived, not edited.
  Its default output is `docs/forward-lock-<start>.json`, so a new registration
  cannot silently overwrite the historical lock. Audit and coverage default
  their start date to the active lock's `forward_start`, and the scheduler,
  scorer, audit and microstructure tools point at the active epoch.
- The intraday nowcast scheduler now persists two tracks per station cutoff:
  the newest PIT artifact with shadow fills for paper trading, and the forward
  lock's primary version without fills for the blind holdout. It verifies the
  lock manifest hash, registry SHA, config and cutoff; `--no-forward-lock`
  disables the evaluation track. This prevents live retraining from starving
  `audit_forward_predictions`, which had been degraded since the 2026-11-13
  switch to a newer nowcast version. The 2026-11-13 gap is permanent and
  documented; the active 2026-11-14 epoch restores coverage.
- `daily_refresh.py --calibration-latest` auto-selects the newest registered
  calibration artifact for each forecast lead (`data_cutoff <` the active
  epoch start and `< target date`), verifies its family/lead/version/SHA
  scope, and leaves leads without an artifact uncalibrated with a warning. It is
  mutually exclusive with explicit `--calibration-artifact` paths; the forward
  holdout is never fitted.
- Intraday nowcast shadow fills now apply the latest PIT drift snapshot by
  default (`nowcast_intraday.py --no-drift` opts out). The 2026-11-13 snapshot
  was regenerated with all 10 `nowcast@15` scopes, and a missing scope fails
  the fill instead of silently persisting an un-sized decision.
- Shadow fills now apply the persisted drift multiplier by default in
  `shadow_cycle.py` (`shadow_fills.py --drift-latest`; `--drift-json` supports
  replay). The multiplier scales only `max_shares` per
  station/model/lead/statistic, pauses at ×0, and is recorded on
  `shadow_decisions` (`drift_multiplier`, `drift_reason`, migration 0023) for
  audit. `--no-drift` restores full size; missing or stale reports fail closed.
  Calibrated run models resolve to their base drift scope, and a cycle whose
  fills fail still settles and reports existing decisions; a report with no
  matching scope for any executable row exits non-zero instead of silently
  producing zero trades.
- The daily refresh now retrains and registers one point-in-time METAR nowcast
  residual artifact per cutoff (`nowcast-<hour>-<date>-<base>-lead<N>`) and
  verifies its family, config and SHA before reuse. The intraday nowcast
  scheduler therefore stops pinning the first registered artifact and picks up
  the newest PIT model each day. `--build-only` warms it before market
  collection; `--skip-nowcast` restores the previous manual-only behavior.
  A nowcast build/verify failure is a warning by default so an observation gap
  cannot abort book collection or prediction persistence; `--require-nowcast`
  makes it fatal for CI/deploy checks. The last registered artifact stays in
  service and the admin freshness check surfaces staleness.
- The daily shadow cycle now writes `artifacts/shadow/report-<target>.json` after
  settlement with `shadow_report.py --json-out`; `--skip-report` opts out. The
  report remains read-only and is not yet compared with the backtest. It is
  written atomically with `start`/`end` metadata. The scheduler now treats
  decisions plus a readable report covering the expected horizon as the
  completion marker, so a failed, partial or short report is retried instead of
  being skipped.
- Healthcheck admin liveness: when `ADMIN_PASSWORD` or
  `ADMIN_ALLOW_ANONYMOUS` configures the console, the check probes the local
  admin `/healthz` and reports a critical `admin` issue if the console is
  unreachable or returns non-200. It is included in webhook alerts and
  JSON (`admin: ok|critical|disabled`), with `ADMIN_HEALTH_URL`/`--admin-url` and
  `--no-admin-check` overrides.
- Admin console delivery: HTTP responses over 1 KiB are gzip-compressed, and the
  five dashboard routes are lazy-loaded into separate chunks. The initial JS is
  now 370 KB (115 KB gzip); Overview, Models, Paper, Data and Ops load on demand.
  Verified at a 390 px viewport with no horizontal page overflow.
- Admin integration tests now execute `AdminStore` against Postgres and hit every
  read endpoint through FastAPI, so SQL and JSON contracts are covered in CI rather
  than only the fake-store unit tests.
- Admin ops hardening: `/readyz` checks Postgres, API responses are `Cache-Control:
  no-store`, secure deployments emit HSTS, login throttling returns `Retry-After`,
  and the SPA has a manual refresh action plus a route-level error boundary. CI now
  typechecks and builds the frontend independently of the Docker job.
- Admin security hardening: `ADMIN_DATABASE_URL` supports a read-only Postgres
  role, `ADMIN_ALLOW_ANONYMOUS` and `ADMIN_PASSWORD` are now mutually exclusive,
  and anonymous mode cannot bypass a configured password. SPA deep links and
  immutable asset caching are covered by tests.
- Read-only admin console at `127.0.0.1:8080`: FastAPI JSON API under `/api/v1`
  backed by `SELECT`-only queries, plus a React 19/TypeScript 7/Vite 8 SPA. It
  shows system health, prediction runs, the shadow ledger, source freshness and
  autonomy readiness. Auth is a signed HttpOnly `SameSite=Lax` cookie with
  per-IP login throttling; automation may use `ADMIN_API_TOKEN`. Docker builds
  the SPA in a Node stage and removes Node from the runtime image; systemd gets
  `polyweather-admin.service`. Without `ADMIN_PASSWORD` the admin process exits
  cleanly and the data/paper jobs continue.
- Dependency refresh to current releases: FastAPI 0.162.5, uvicorn 0.54,
  psycopg 3.3.9, httpx 0.28.1, Pydantic 2.14.3, React 19.3, TypeScript 7.0.2,
  Vite 8.3.8 and TanStack Query 5.107.1. TypeScript 7 required dropping
  `baseUrl` from `tsconfig.json`.
- Drift reporting now covers the production `nowcast@15` model. The report
  reconstructs the anchor from the registered nowcast config and archived
  observations before the local cutoff, emits scope `(station, nowcast@15,
  lead=1, statistic)`, and matches the key written by `prediction_runs`.
  `preflight_orders --drift-json` matched a real nowcast run with
  `drift_paused=0`, while a same-lead ensemble run retained its drift
  multipliers because non-member scopes are excluded from the ensemble
  context. `--no-nowcast` disables the added scopes. No artifact file is
  required at runtime because the config comes from `model_versions`.
- Explicit market-blend inference. `predict_brackets.py --market-blend-weight W`
  blends the calibrated ladder with a complete fresh normalized last-price ladder
  (`latest_price`) in logit space and renormalizes; it requires every bracket price, respects
  `--market-price-max-age-seconds`, and prints `market_blend=skip:<reason>` instead of
  imputing when the ladder is incomplete, stale, or non-positive. Persisted runs
  record `market_blend` (weight, source, max age, applied/skipped counts, skip
  reasons) in the run config. Default off;
  last-price OOS validation and executable costs are still missing. The
  diagnostic `--calibration-blend-weights` applies a fixed market blend after
  calibration/shrinkage; beta+0.5+0.5 on the same 176 signals as the raw-blend in-sample pooled run gives Brier 0.1892 vs raw blend
  0.1907, log loss 0.3931 vs 0.3991, RPS 0.1214 vs 0.1211, ECE 0.0137 vs
  0.0158, top-1 0.8864 vs 0.8807. A paired date-cluster bootstrap against the
  raw blend gives Brier `[-0.0057,+0.0024]`, log loss `[-0.0145,+0.0027]`, and
  RPS `[-0.0027,+0.0034]`; all include zero, so calibration is not shown to add
  value. It is exploratory (weights selected on this sample), not promoted.
  Decision rule: promote only if the paired vs-raw-blend CI excludes zero for
  Brier and log loss and RPS is not clearly worse; otherwise stop tuning this
  variant.
- Probability-calibration artifacts for the ensemble route. `walk_forward_ensemble.py
  --artifact-out PATH --model-version V` writes and registers the final
  isotonic/beta calibrator with family `probability_calibration`; it refuses
  `--end >= 2026-11-10`, so the forward holdout is never fitted.
  `predict_brackets.py --calibration-artifact` verifies the registered SHA,
  PIT cutoff, lead, base family and `base_models` against the loaded
  components, then calibrates point probabilities while retaining/widening
  `p_lcb`/`p_ucb`. `daily_refresh.py --calibration-artifact` accepts one layer
  per lead and uses `model=ensemble+calibration` for idempotency. Real
  3-model GFS+ECMWF+ICON lead-1 artifact: 80,560 pairs, cutoff 2026-11-08,
  SHA `b53e109c973a…`; metrics 2025-03→2026-11-09 n=7,360: Brier **0.7449→0.7398**,
  log loss **1.6084→1.5613**, ECE **0.0175→0.0023**, top-1 0.357→0.358.
  Historical/inspected data, not a blind or promotion result. A 2-model
  artifact is rejected against the 3-model bundle. Artifacts written by this path record
  `bracket_source=synthetic_local_ladder`, `ladder_radius`, `ladder_width` and `kinds`;
  it is fitted on 2 °F synthetic bands, so applying it to live market
  `catalog.brackets` is unvalidated extrapolation.
- Market-ladder calibration for the nowcast route. `benchmark_closed.py
  --nowcast-cutoff 15 --calibration-artifact-out PATH
  --calibration-model-version V` fits and registers an isotonic/beta calibrator
  on the actual closed `catalog.brackets`, not synthetic bands; it refuses
  `--end >= 2026-11-10` and requires `--nowcast-cutoff`. The artifact records
  `bracket_source=market_catalog`, `base_model_family=metar_nowcast_empirical_residual`
  and `base_models=[--model]`. Real artifact
  `calibration-isotonic-nowcast-market-2026-11-08-highest`: 1,936 pairs, cutoff
  2026-11-08, SHA `b726b6c69559…`, `kinds=["highest"]`; source sample Brier 0.2134 vs market
  0.2740, ECE 0.0196, slope 1.4259. The source is in-sample for the fit, not
  an OOS result. `predict_brackets --nowcast-artifact --calibration-artifact`
  smoke on KLAX 2026-11-10 calibrated 11 highest brackets and skipped
  lowest. Market-source artifacts without `kinds` are refused.
  `benchmark_closed --nowcast-calibration-walk-forward` adds a PIT OOS
  diagnostic (26 refits, min 500 pairs, n=176, method selectable via
  `--calibration-method`). Isotonic: Brier 0.2134→0.2337, log loss
  0.4949→0.8436, RPS 0.1482→0.1591, ECE 0.0196→0.0099, top-1 0.8580.
  Beta: Brier 0.2134→0.2143, log loss 0.4949→0.4814, RPS 0.1482→0.1475,
  ECE 0.0196→0.0087, slope 1.4259→1.0193, top-1 0.8580. Neither is
  promoted: beta improves log loss/RPS/ECE/slope but every delta CI includes
  zero and Brier does not improve; the beta artifact
  `calibration-beta-nowcast-market-2026-11-08-highest` (SHA `ac8ade34…`) is a
  forward-shadow candidate only. `--calibration-shrinkage` blends the
  calibrated ladder toward raw before renormalization. A fixed 0.5 weight was
  selected on the same 176-event sample, so its CI is selection-biased and
  exploratory (Brier 0.2107, log loss 0.4754, RPS 0.1448, ECE 0.0136, slope
  1.2434). Nested prior-only selection (`--calibration-shrinkage-select`,
  Brier objective, min 30 prior events) gives Brier 0.2132, log loss 0.4877,
  RPS 0.1467, ECE 0.0163, slope 1.2788; every delta CI includes zero, with
  weights `0.00:11,0.25:16,0.50:8,1.00:1`. The artifact
  `calibration-beta-nowcast-market-2026-11-08-highest-s050`
  (SHA `6e4a8ddf…`, `shrinkage=0.50`) is registered and applied by
  `predict_brackets`, but it remains an exploratory candidate, not promoted.
  Ensemble calibration remains synthetic-ladder based.
- Forward scoring now reports **probability calibration slope** and **10-bin
  reliability** alongside Brier/log loss/ECE/top-1. `evaluate_predictions.py
  --aggregate` includes the bins in `--json`; `--reliability` prints the table
  (`mean_probability` vs `observed_rate`). A single outcome class yields
  `null`, not a fake zero; a near-separated fit can return a very large finite
  slope, so the bins are the companion diagnostic. First reserved target
  (2026-11-10, primary nowcast, 110 brackets): slope **0.8838**, 98/110
  brackets in `[0, 0.1)` with mean 0.0065 vs observed 0.0102. This is one
  target and does not clear G2.
- `scripts/execution_style_report.py` (`make execution`) adds a read-only
  maker/taker ablation on stored books, quotes and trades. Taker entry walks the
  ask ladder and charges the fee per level; maker entry rests at the best bid
  with **fee 0**, no rebate credit, and fills on the first crossing quote or
  accumulated SELL trades. Both mark out at the same absolute exit using the
  executable bid, and books within `horizon + quote_gap` of market end are
  excluded. Smoke 2026-11-10→11, 5 shares, 1/5/60 m: 5,011 selected books
  (4,903 observable) / 81 tokens; at 60 m taker 2,887 markouts at **−3,619 bps**
  mean; maker 657 fills (**13.1%**) at **−2,054 bps**; paired 596, maker −
  taker **+1,520 bps**, positive delta rate 100% (mechanical: bid entry vs ask
  entry, same exit). At 1 m/5 m taker marks **−3,158/−3,590 bps** and maker
  fills 17/82 (**0.3%/1.6%**) at **−2,289/−2,007 bps**. The report now groups
  every horizon under `by_horizon` and keeps the selected-book denominator
  constant across them. Maker fills ignore queue position, so the fill rate is
  an upper bound; the numbers are descriptive, not a P&L claim.
- One-command Docker Compose deployment: a single supervised `app` container
  (collector, WSS, shadow scheduler and an in-container `supercronic` timer)
  plus Postgres. The entrypoint applies migrations before starting supervisord,
  so `docker compose --env-file .env -f docker/compose.yaml up -d --build` is
  the only startup command. The runtime image contains no Rust or build toolchain; `supervisor`
  is a `docker` extra in `pyproject.toml`. Compose is invoked with
  `--env-file .env`, so the root `POSTGRES_*` and `DOCKER_DATABASE_URL` values
  are honored during interpolation. Registry artifact paths are resolved
  under `ARTIFACTS_DIR`, so a host database can be migrated by copying
  `artifacts/` into the container volume without rewriting `model_versions`.
- `scripts/markout_report.py` and `src/polyweather/ops/markouts.py` add
  read-only 1/5/60-minute post-fill markouts for shadow BUYs. The report uses
  the latest quote near each horizon and separates the gross mid move from the
  net executable-bid move after the recorded entry fee (exit fee not modeled);
  missing quotes are counted, not imputed. It now also reports **entry
  slippage** (`fill_average_price - best_ask`) and a `swept_entry` flag above
  one tick, so ask-ladder sweeps are not misread as post-fill adverse
  selection. KSEA decision 142 (2026-11-10): best ask 0.44, 100-share fill
  average 0.65935, entry slippage 0.21935; the 1 m net markout −0.3309 is
  mostly the sweep, not a stale quote. `make markouts` wraps the report.
- Capital-path cost sensitivity for Gate G3: `--economic-stress` now includes
  `fee_plus_50` and `fill_minus_30`. The fee scenario increases each selected
  trade's fee by 50% and reduces P&L by the extra fee; the fill scenario
  deploys only 70% of each daily allocation and leaves the rest in cash.
  `walk_forward_bankroll` exposes the same `fill_fraction` input. 2026-11-02→08,
  +5¢ spread, 5% fee, 900 s price lag: nowcast base 1,255.1221; `fee_plus_50`
  1,243.7585; `fill_minus_30` 1,176.3635. The baseline stays at 478.2969
  because its 28 selected trades lose: a losing trade's P&L is `-cost`, so a
  higher fee reduces shares but not the allocated loss. These are sensitivities,
  not venue fill simulations.
- `benchmark_closed.py --report-json PATH` writes a versioned Gate G3 JSON
  report (`schema_version=1`) with window/config, model Brier/log-loss/top-1,
  G2 RPS/ECE/calibration, economic hit/selection rates and P&L CI, capital-path
  walk-forward, stress scenarios, stale-quote results, explicit caveats, and an
  optional Nautilus replay section. A baseline-only run writes `nowcast: null`;
  a missing nowcast after `--nowcast-cutoff` still writes the baseline report
  before returning. Verified 2026-11-02→08 with `--nowcast-cutoff 15 --economic
  --economic-walk-forward --economic-stress --max-price-age-min 30
  --spread-cents 5 --fee-rate 0.05 --price-lag-sec 900`: baseline 28 trades,
  final 478.2969; nowcast 10 trades / 8 wins, final 1,255.1221. Baseline-only
  2026-11-08 writes `nowcast: null`.

## [0.2.0] - 2026-11-12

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

### Fixed

- Ship the `polyweather.data` package (`gamma`, `clob`, `metar`, `wss`,
  `iem`, `nws_cli`, `forecasts`, `previous`) in the repository and source
  distributions. The runtime `/data/` ignore is now anchored to the repository
  root so it no longer masks package source.
- Pin Ruff's first-party package list so lint results do not depend on the
  interpreter or checkout layout.

## [0.1.0] - 2026-11-11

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

[Unreleased]: https://github.com/Rodvask/PolyWeather/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/Rodvask/PolyWeather/releases/tag/v0.2.0
[0.1.1]: https://github.com/Rodvask/PolyWeather/releases/tag/v0.1.1
[0.1.0]: https://github.com/Rodvask/PolyWeather/releases/tag/v0.1.0
