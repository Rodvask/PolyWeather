# Commands

All scripts read `DATABASE_URL` (or `--dsn`) and `.env` through `make`.

| Script | Purpose |
|---|---|
| `scripts/engine.py [--once]` | Trading engine loop; `ENGINE_MODE` defaults to paper |
| `scripts/reset_consensus.py` | Move `ENGINE_CONSENSUS_RESET_AT` in `.env` to now (`make reset-consensus` also restarts Docker) |
| `scripts/collect_wss.py` | WSS quotes/trades for same-day highest ladders of the trading stations |
| `scripts/probe_feeds.py [--once]` | Records when FMI/JMA 10-minute and NEA 1-minute readings and METARs of EFHK, RJTT and WSSS first appear, with heartbeats in `data_health` |
| `scripts/feed_latency_report.py --days 7` | Whether those feeds report before the METAR and before the market (needs `quote_ticks`, kept 8 days) |
| `scripts/backfill_iem.py --recent-days 3` | IEM METAR archive backfill (default stations: trading stations) |
| `scripts/healthcheck.py [--json] [--no-alert]` | Checks METAR per tracked station, `quote_ticks`, `engine_cycles` per mode (paper required), and `data_health` |
| `scripts/prune_quote_ticks.py --apply --keep-days 8` | Quote retention |
| `scripts/prune_trade_ticks.py --apply --keep-days 8` | Trade retention |
| `scripts/prune_wss_book_updates.py --apply --keep-hours 30` | Drains L2 snapshots recorded by older versions |
| `scripts/migrate.py` | Apply migrations |
| `scripts/admin_server.py` | Admin dashboard |
| `scripts/alert_unit_failure.py <unit>` | systemd OnFailure webhook |

## Engine settings

These are environment variables. See `.env.example` and `src/polyweather/engine/config.py`.

| Variable | Default |
|---|---|
| `ENGINE_MODE` | `paper` (`live` requires `ENGINE_LIVE_CONFIRM=I-UNDERSTAND-REAL-MONEY` and `POLYMARKET_PRIVATE_KEY`) |
| `ENGINE_PAPER_BANKROLL` / `ENGINE_LIVE_BANKROLL` | 100 / 20 |
| `ENGINE_MIN_PROB` / `ENGINE_MIN_EDGE` | 0.80 / 0.05 |
| `ENGINE_KELLY_FRACTION` | 0.25 |
| `ENGINE_MAX_ORDER_FRACTION` / `ENGINE_MAX_EVENT_FRACTION` / `ENGINE_MAX_TOTAL_FRACTION` | 0.10 / 0.10 / 0.90 |
| `ENGINE_EXIT_MARGIN` / `ENGINE_TAKE_PROFIT` | 0.01 / 0.98 |
| `ENGINE_DAILY_LOSS_LIMIT` | 0.15 |
| `ENGINE_STATIONS` | empty, which means all trading stations (ICAO list) |
| `ENGINE_INTERVAL_S` | 60 |
| `ENGINE_HALT_FILE` | `.runtime/HALT` |
