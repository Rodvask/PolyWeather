# Command reference

All commands assume the repository root. Docker is the recommended runtime;
the Python examples use the local `.venv` created by `make setup`.

```bash
uv sync --extra dev
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
docker compose --env-file .env -f docker/compose.yaml up -d
# Read-only admin console (set ADMIN_PASSWORD and ADMIN_SECRET in .env first):
# Remote HTTPS via Caddy: https://5-189-164-189.sslip.io
cd web/admin && npm ci && npm run build && cd ../..
.venv/bin/python scripts/admin_server.py
# or: make web && make admin
.venv/bin/python scripts/collect.py
.venv/bin/python scripts/collect_metar.py
.venv/bin/python scripts/collect_forecasts.py
.venv/bin/python scripts/collect_previous.py
.venv/bin/python scripts/backfill_iem.py --start 2024-01-01 --end 2026-11-10
.venv/bin/python scripts/backfill_labels.py --start 2025-01-01
.venv/bin/python scripts/backfill_iem.py --recent-days 3
.venv/bin/python scripts/backfill_labels.py --recent-days 3
.venv/bin/python scripts/backfill_previous.py --start 2024-01-01
.venv/bin/python scripts/backfill_previous.py --models ncep_nbm_conus --leads 1 --start 2024-10-08 --end 2026-11-09
.venv/bin/python scripts/build_persistence_baseline.py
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
.venv/bin/python scripts/predict_brackets.py --target 2026-11-10 --lead 1 --as-of 2026-11-10T23:30:00Z --station KLAX --nowcast-artifact artifacts/models/nowcast-gfs-15h-2026-11-09.json --nowcast-sources aviationweather,iem_asos --calibration-artifact artifacts/models/calibration-beta-nowcast-market-2026-11-08-highest-s050.json --market-blend-weight 0.5
# --ladder-floor runs the epsilon-floored challenger ladder:
# max(count/N, eps) renormalized, no Laplace pseudo-count. It is only accepted
# with a challenger artifact whose config records the same floor (the
# production and forward-lock artifacts reject it), and running a challenger
# artifact without the flag is rejected too.
.venv/bin/python scripts/predict_brackets.py --target 2026-11-16 --lead 1 --as-of 2026-11-16T23:30:00Z --station KLAX --nowcast-artifact artifacts/models/nowcast-15-2026-11-15-gfs_seamless-lead1-floor1e-3.json --ladder-floor 0.001 --persist
.venv/bin/python scripts/backfill_closed_events.py --start 2026-11-02 --end 2026-11-08 --cities los-angeles,houston,denver,seattle,miami --kinds highest --fidelity 15
.venv/bin/python scripts/backfill_closed_events.py --discover --start 2025-01-01 --end 2025-12-31 --kinds highest --fidelity 15
.venv/bin/python scripts/data_quality_report.py --start 2025-01-01 --end 2025-12-31 --json
.venv/bin/python scripts/benchmark_closed.py --start 2026-11-02 --end 2026-11-08 --cutoff-hour 6
.venv/bin/python scripts/benchmark_closed.py --start 2026-11-02 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --max-price-age-min 30 --nowcast-group regime
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --max-price-age-min 30 --nowcast-calibration-walk-forward --calibration-method beta --calibration-shrinkage 0 0.25 0.5 0.75 1
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --max-price-age-min 30 --nowcast-calibration-walk-forward --calibration-method beta --calibration-shrinkage 0 0.25 0.5 0.75 1 --calibration-shrinkage-select --calibration-shrinkage-min-events 30 --calibration-shrinkage-objective brier
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --max-price-age-min 30 --kinds highest --calibration-artifact-out artifacts/models/calibration-beta-nowcast-market-2026-11-08-highest-s050.json --calibration-model-version calibration-beta-nowcast-market-2026-11-08-highest-s050 --calibration-method beta --calibration-shrinkage 0.5
.venv/bin/python scripts/benchmark_closed.py --start 2026-09-15 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --max-price-age-min 30 --nowcast-group regime --by-station
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --distribution student_t
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --model ncep_nbm_conus --distribution student_t
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --max-price-age-min 30 --blend-weights 0,0.25,0.5,0.75,1 --blend-min-history 30 --blend-objective brier --blend-group regime
# --ladder-floor replaces the Laplace pseudo-count with an epsilon probability
# floor, max(count/N, eps) renormalized, with no pseudo-count. It sets
# --smoothing to 0 and is rejected with --smoothing > 0.
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --ladder-floor 0.001
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --ladder-floor 0.001 --report-json artifacts/g3-floor.json
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --economic --max-price-age-min 30 --spread-cents 5 --price-lag-sec 900
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --kinds lowest --max-price-age-min 30 --price-lag-sec 900
.venv/bin/python scripts/benchmark_latency.py
.venv/bin/python scripts/benchmark_latency.py --json
.venv/bin/python scripts/benchmark_closed.py --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15 --economic-sweep --max-price-age-min 30 --price-lag-sec 900 --sweep-spread-cents 2,5,10 --sweep-fee-rates 0.05 --sweep-min-edges 0.02,0.05,0.10
.venv/bin/python scripts/audit_settlement_alignment.py --start 2026-10-04 --end 2026-11-08 --kinds highest
.venv/bin/python scripts/shadow_fills.py --run-id 27 --max-book-age-seconds 300 --statistics highest --persist
.venv/bin/python scripts/shadow_fills.py --run-id 27 --drift-latest --persist
.venv/bin/python scripts/shadow_fills.py --run-id 27 --drift-json artifacts/drift.json --persist
.venv/bin/python scripts/settle_shadow.py --start 2026-11-10 --end 2026-11-10
.venv/bin/python scripts/settle_shadow.py --start 2026-11-10 --end 2026-11-13 --resettle --dry-run
.venv/bin/python scripts/settle_shadow.py --start 2026-11-10 --end 2026-11-13 --resettle
.venv/bin/python scripts/shadow_report.py
.venv/bin/python scripts/shadow_report.py --json
.venv/bin/python scripts/shadow_report.py --end 2026-11-11 --json-out artifacts/shadow/report-2026-11-11.json
.venv/bin/python scripts/shadow_marks.py --as-of 2026-11-11T12:00:00Z
.venv/bin/python scripts/shadow_marks.py --json
.venv/bin/python scripts/markout_report.py --start 2026-11-10 --end 2026-11-12 --horizons 1,5,60
.venv/bin/python scripts/execution_style_report.py --start 2026-11-10 --end 2026-11-11 --shares 5 --horizons 1,5,60
.venv/bin/python scripts/shadow_cycle.py --date 2026-11-10 --horizon 2 --dry-run
.venv/bin/python scripts/shadow_cycle.py --date 2026-11-10 --horizon 2
# --calibration-candidates also persists ensemble+calibration predictions for
# evaluation; they never create shadow fills. The scheduler enables this.
.venv/bin/python scripts/shadow_cycle.py --date 2026-11-10 --horizon 2 --calibration-candidates
# --no-drift disables the latest drift snapshot; --max-drift-age-days bounds its age.
.venv/bin/python scripts/shadow_cycle.py --date 2026-11-10 --horizon 2 --no-drift
.venv/bin/python scripts/shadow_scheduler.py --once --dry-run
.venv/bin/python scripts/shadow_scheduler.py --once
.venv/bin/python scripts/shadow_scheduler.py --at 12:00
.venv/bin/python scripts/nowcast_intraday.py --dry-run --as-of 2026-11-10T20:05:00Z
.venv/bin/python scripts/nowcast_intraday.py --once
# Nowcast shadow fills use the latest drift snapshot; --no-drift opts out.
.venv/bin/python scripts/nowcast_intraday.py --once --no-drift
# The scheduler also persists the forward-lock primary; --no-forward-lock opts out.
.venv/bin/python scripts/nowcast_intraday.py --once --no-forward-lock
# --challenger-floor also derives, registers and persists the epsilon-floored
# challenger of the live artifact (own model_version, no fills). Off by default;
# both deploy runtimes pass it, so the challenger track is persisted.
.venv/bin/python scripts/nowcast_intraday.py --once --challenger-floor 0.001
.venv/bin/python scripts/nowcast_intraday.py --dry-run --challenger-floor 0.001 --as-of 2026-11-14T23:05:00Z
.venv/bin/python scripts/healthcheck.py
.venv/bin/python scripts/healthcheck.py --json
.venv/bin/python scripts/healthcheck.py --strict
ALERT_WEBHOOK_URL=https://hooks.slack.com/services/... .venv/bin/python scripts/healthcheck.py
.venv/bin/python scripts/healthcheck.py --webhook-url https://discord.com/api/webhooks/...
.venv/bin/python scripts/healthcheck.py --no-alert --json
# probes admin /healthz automatically when ADMIN_PASSWORD is set
.venv/bin/python scripts/healthcheck.py --admin-url http://127.0.0.1:8080/healthz
.venv/bin/python scripts/healthcheck.py --no-admin-check
.venv/bin/python scripts/collector_loop.py --dry-run
.venv/bin/python scripts/collector_loop.py --once
.venv/bin/python scripts/collector_loop.py
.venv/bin/python scripts/collect_cli.py --dry-run
.venv/bin/python scripts/collect_cli.py
.venv/bin/python scripts/daily_refresh.py --build-only
.venv/bin/python scripts/daily_refresh.py --dry-run
.venv/bin/python scripts/daily_refresh.py --force
.venv/bin/python scripts/daily_refresh.py --force --calibration-latest
.venv/bin/python scripts/daily_refresh.py --force --ignore-champion
.venv/bin/python scripts/forward_epoch.py --start 2026-12-06 \
  --primary-version nowcast-15-2026-11-12-gfs_seamless-lead1 \
  --secondary-version ensemble-equal-weight-refresh-2026-11-12-lead1 \
  --secondary-version ensemble-equal-weight-refresh-2026-11-12-lead2 \
  --out docs/forward-lock-2026-12-06.json
.venv/bin/python scripts/evaluate_predictions.py --forward-only --forward-lock docs/forward-lock-2026-12-06.json --aggregate
# --aggregate also breaks every version down per station (ladders, Brier, log
# loss, calibration slope and market skill on that station's quoted rows), as
# "  station=<id> ladders=.. sufficient=.. ..." lines after the version line
# and as a "stations" key per aggregate record with --json. A station below 10
# settled ladders is flagged sufficient=false and reports no slope.
.venv/bin/python scripts/evaluate_predictions.py --forward-only --forward-lock docs/forward-lock-2026-12-06.json --aggregate --reliability
.venv/bin/python scripts/evaluate_predictions.py --forward-only --forward-lock docs/forward-lock-2026-12-06.json --aggregate --json
.venv/bin/python scripts/evaluate_predictions.py --start 2026-11-10 --forward-only --no-decision-cutoff --all-runs
.venv/bin/python scripts/challenger_report.py --start 2026-11-10 --family <family> --lead 1 --json
# Each version score carries the same per-station rows under "stations"; the
# text report prints them after the version line.
.venv/bin/python scripts/calibration_ab.py --start 2026-11-10 --end 2026-11-14
.venv/bin/python scripts/calibration_ab.py --start 2026-11-10 --lead 1 --json
.venv/bin/python scripts/forward_coverage.py
.venv/bin/python scripts/forward_coverage.py --json
.venv/bin/python scripts/audit_forward_predictions.py --lock docs/forward-lock-2026-12-06.json
.venv/bin/python scripts/audit_forward_predictions.py --lock docs/forward-lock-2026-12-06.json --record-health
.venv/bin/python scripts/audit_forward_predictions.py --lock docs/forward-lock-2026-12-06.json --json
.venv/bin/python scripts/forward_microstructure.py --target-date 2026-11-10 --details --json-out artifacts/forward/microstructure-2026-11-10.json
.venv/bin/python scripts/forward_microstructure.py --target-date 2026-11-10 --statistics highest,lowest
.venv/bin/python scripts/predict_brackets.py --champion --champion-family equal_weight_residual_ensemble --target 2026-11-10 --lead 1
.venv/bin/python scripts/drift_report.py --start 2026-09-01 --end 2026-11-09 --json --json-out artifacts/drift.json
# The report adds the registered nowcast@15 scope by default; --no-nowcast omits it.
.venv/bin/python scripts/drift_report.py --start 2026-09-01 --end 2026-11-09 --no-nowcast
make drift ARGS='--start 2026-09-01 --end 2026-11-09'
.venv/bin/python scripts/drift_backtest.py --start 2026-08-01 --end 2026-11-02 --horizon 7 --label-mode retrospective
.venv/bin/python scripts/preflight_orders.py --run-id <run_id> --drift-json artifacts/drift.json
.venv/bin/python scripts/preflight_orders.py --run-id <run_id> --drift-latest
.venv/bin/python scripts/promote_model.py --version <model_version>
.venv/bin/python scripts/promote_model.py --version <model_version> --apply --confirm-version <model_version> --reason "..."
.venv/bin/python scripts/promote_model.py --rollback --family <family> --lead <lead>
.venv/bin/python scripts/promote_model.py --rollback --family <family> --lead <lead> --apply --confirm-version <previous_version> --reason "..."
.venv/bin/python scripts/backfill_prices.py
.venv/bin/python scripts/smoke_polymarket.py
# backtest_nautilus/replay_*_nautilus keep their historical names; they run the
# in-repo fill engine (src/polyweather/execution/fill_engine.py).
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
# --fill-engine is an alias of --nautilus (in-repo fill/settlement engine).
.venv/bin/python scripts/benchmark_closed.py --start 2026-11-02 --end 2026-11-08 \
  --cutoff-hour 6 --nowcast-cutoff 15 --economic --max-price-age-min 30 \
  --spread-cents 5 --price-lag-sec 900 --fill-engine
.venv/bin/python scripts/reconcile_shadow_l2.py --all
.venv/bin/python scripts/data_gap_report.py --hours 2 --warmup-minutes 10
.venv/bin/python scripts/collect_wss.py --seconds 30
.venv/bin/python scripts/collect_wss.py
# Top-of-book quotes, at most one per token per 10 s (latest state is kept).
.venv/bin/python scripts/collect_wss.py --quote-seconds 10
# Full-book snapshots, at most one per token per 60 s while the book changes.
.venv/bin/python scripts/collect_wss.py --snapshot-seconds 60
# Re-discover markets this often while connected, subscribing new tokens on the open socket (default: 60).
.venv/bin/python scripts/collect_wss.py --rediscover-minutes 60
# Raw WSS snapshot retention: dry run first, then apply (30 h keeps the 24 h G1 window).
.venv/bin/python scripts/prune_wss_book_updates.py --keep-hours 30
.venv/bin/python scripts/prune_wss_book_updates.py --keep-hours 30 --apply
# Raw quote-tick retention: 8 days bounds the largest raw table.
.venv/bin/python scripts/prune_quote_ticks.py --keep-days 8
.venv/bin/python scripts/prune_quote_ticks.py --keep-days 8 --apply
# Forward trade ticks: 8 days, the same window the quote retention keeps.
.venv/bin/python scripts/prune_trade_ticks.py --keep-days 8
.venv/bin/python scripts/prune_trade_ticks.py --keep-days 8 --apply
# REST books: 30 days; a book a prediction or paper/shadow row used is never deleted.
.venv/bin/python scripts/prune_book_snapshots.py --keep-days 30
.venv/bin/python scripts/prune_book_snapshots.py --keep-days 30 --apply
# Gamma catalog churn: 30 days; the newest vintage per market/event is always kept.
.venv/bin/python scripts/prune_catalog_snapshots.py --keep-days 30
.venv/bin/python scripts/prune_catalog_snapshots.py --keep-days 30 --apply
# data_api_trades/data_api_activity have no pruner: they are the permanent Data
# API research corpus from January 2025. scripts/prune_data_api.py only refuses
# (exit 2) so a stale schedule entry cannot delete the corpus.
.venv/bin/python scripts/prune_data_api.py --apply
# Each pruner takes a per-table pg_try_advisory_lock and exits 0 printing
# "skipped <table>: advisory lock held by another retention run" when a cron and
# a systemd run overlap. With --json a skipped run prints the same shape as a
# run that did work (table, applied/candidates/deleted/batches) plus
# "skipped": true, the reason, and its window: keep_days, or keep_hours for
# prune_wss_book_updates. The legacy pruners' older extra "locked": false key
# was dropped when they adopted the shared shape; nothing in the repo, admin or
# ops code read it. Every spec window is also its floor, so a shorter
# --keep-days is rejected; the legacy --keep-hours floor is the 24 h G1 window
# under the 30 h default. Catalog windows count reception age (created_at), so a
# historical backfill keeps its full window. An applied run records
# data_health.prune_<table>.
# Snapshot-anchored WSS replay; fails closed if the token has no WSS snapshot.
.venv/bin/python scripts/wss_l2_replay.py --latest --json
.venv/bin/python scripts/volume_report.py --days 30
.venv/bin/python scripts/spread_report.py
.venv/bin/python scripts/market_metadata.py
.venv/bin/python scripts/sweep_settlements.py --days 8
.venv/bin/python scripts/smoke_settlement.py \
  highest-temperature-in-los-angeles-on-november-8-2026 \
  --icao KLAX --timezone America/Los_Angeles --unit F --kind highest
```

The local DB listens on `127.0.0.1:5433` (user `polyweather`, password from
`POSTGRES_PASSWORD` in `.env`); scripts read `DATABASE_URL` and fall back to a
password-less DSN, so set `DATABASE_URL` (or `PGPASSWORD`). Storage
integration tests run only when `TEST_DATABASE_URL` is defined.
