# Deployment

There are two runtimes: Docker Compose (recommended) and Linux user systemd. Run only one of them at a time.

PolyWeather is in development: keep `ENGINE_MODE=paper`. Live trading is [not recommended for now](../README.md#live-mode).

## Docker

The `app` container runs migrations at startup, then supervises these processes:

| Process | Command |
|---|---|
| engine | `scripts/engine.py` (mode from `.env`, paper by default) |
| wss | `scripts/collect_wss.py` (restarted every 6 h) |
| feeds | `scripts/probe_feeds.py` (records when high-frequency station feeds and METARs first appear) |
| admin | `scripts/admin_server.py` (exits cleanly without `ADMIN_PASSWORD`) |
| scheduler | `supercronic` running `docker/crontab` |

| Cron (UTC) | Job |
|---|---|
| every 5 min | `healthcheck.py` |
| 06:15, 18:15 | `backfill_iem.py --recent-days 3` |
| 00/06/12/18 :20–:30 | `prune_wss_book_updates.py`, `prune_quote_ticks.py`, `prune_trade_ticks.py` |

Compose also starts the `backup` service by default: it catches up at start
after migrations and writes a daily `pg_dump -Fc` to `BACKUP_HOST_DIR`
(default `/var/backups/polyweather`), recording `data_health.db_backup` for
the app healthcheck. Keep the host directory writable by the service uid (root
by default; set `BACKUP_UID`/`BACKUP_GID` for a custom directory).

`ENGINE_*` and `POLYMARKET_*` reach the container from `.env` through `env_file`. The halt file `.runtime/HALT` lives on the `polyweather_runtime` volume:

```bash
docker compose --env-file .env -f docker/compose.yaml exec app touch .runtime/HALT   # halt
docker compose --env-file .env -f docker/compose.yaml exec app rm .runtime/HALT      # resume
```

The image installs the `live` extra (`polymarket-client`). Paper mode never imports it.

Compose keeps at most 100 MB of logs per container (five files of 20 MB).

### HTTPS

The `web` service (Caddy) serves the admin console on `POLYWEATHER_DOMAIN`
(default `localhost`) and obtains a Let's Encrypt certificate when that name
resolves to the host. To put other sites behind the same Caddy on a shared
host, add untracked `docker/sites/*.caddy` files and, if their upstreams live
on another Docker network, an untracked `docker/compose.local.yaml` overlay;
`make docker-*` picks it up. See `docker/sites/README.md`.

## systemd (user)

`polyweather.target` pulls in these units:

- `polyweather-db.service`
- `polyweather-engine.service`
- `polyweather-wss.service`
- `polyweather-admin.service`
- `polyweather-health.timer` (every 5 min)
- `polyweather-backfill.timer` (06:15 and 18:15 UTC, IEM METAR)
- `polyweather-prune.timer` (every 6 h)
- `polyweather-backup.timer` (daily `docker/backup.sh --once` into `~/.local/share/polyweather/backups`)

The `feeds` research probe runs only in Docker.

When any service fails, `OnFailure` calls `polyweather-alert@.service` to post to `ALERT_WEBHOOK_URL`.

```bash
./deploy/install-systemd.sh --enable    # or: make services
make status
make verify-units
```

## Health

`scripts/healthcheck.py` pages (critical) in these cases:

- A tracked station has no METAR in the last 2 h.
- No quote tick in the last 15 min.
- No paper engine cycle in the last 10 min. Live is checked once it has run.
- The backup is stale or failed.
- The admin console is enabled but does not answer `/healthz`.

The IEM backfill, the feed probes and the pruners only raise warnings.

## Backups

`docker/backup.sh` writes a daily `pg_dump -Fc` of the database, where all state lives, to `BACKUP_HOST_DIR` (default `/var/backups/polyweather`; the systemd timer uses `~/.local/share/polyweather/backups`) and keeps `BACKUP_KEEP` (default 7) dumps. It records `data_health.db_backup`. The Docker Compose `backup` service runs the daily loop and catches up at startup if the newest dump is over a day old; the systemd timer runs the same service once with `--once` instead. Run only one runtime at a time. To restore the newest dump into a scratch database as a check, run `docker compose ... run --rm backup --verify`. It needs free disk space for a full copy of the database.
