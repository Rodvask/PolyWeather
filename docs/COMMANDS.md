# Commands

All scripts read `DATABASE_URL` (or `--dsn`) and `.env` through `make`.

| Script | Purpose |
|---|---|
| `scripts/engine.py [--once]` | Trading engine loop; `ENGINE_MODE` defaults to paper |
| `scripts/consensus_report.py --days 14` | Replays the consensus rule on resolved predictions, compares the log loss of analogs, forecast, blend and market, and sums the engine's own consensus fills |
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

`.env.example` documents the settings and their defaults, and the
[README](../README.md#configuration) lists the most common ones. These advanced
settings appear only here:

| Variable | Default | Meaning |
|---|---|---|
| `ENGINE_FEE_RATE` | `0.01` | Taker fee rate; the fee per share is rate × price × (1 − price) |
| `ENGINE_WINDOW_DAYS` | `30` | Past days count as analogs within this many calendar days of the date |
| `ENGINE_MIN_ANALOGS` | `60` | Fewer analog days than this and the event is not priced |
| `ENGINE_MAX_OBS_AGE_MIN` | `90` | An older latest METAR makes the event stale |
| `ENGINE_REBUY_COOLDOWN_MIN` | `30` | Minutes before a contract just sold can be bought again |
| `ENGINE_HALT_FILE` | `.runtime/HALT` | New orders stop while this file exists |
