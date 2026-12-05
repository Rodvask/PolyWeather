# Deployment

Two supported runtimes: Docker Compose (recommended) and Linux user systemd.
Both run the same paper/shadow automation; neither places live orders.

Run exactly one runtime at a time. Both share the same database and advisory
locks, so starting both duplicates WSS collection, makes one collector exit on
the advisory lock, and lets whichever scheduler wins the daily lock own that
cycle. Stop one runtime before enabling the other.

## Docker

The Compose file defines two containers: `app` and `db`. The `app` container runs migrations on startup and then supervises four processes:

| Process | Command |
|---|---|
| collector | `scripts/collector_loop.py --cli-interval 3600` |
| WSS | `scripts/collect_wss.py` (restarted every 6 h) |
| shadow | `scripts/shadow_scheduler.py` |
| scheduler | `supercronic` with the jobs below |

| Cron job (UTC) | Command |
|---|---|
| every 10 min | `nowcast_intraday.py --once --challenger-floor 0.001` |
| every 15 min | `ops_dashboard.py --hours 24`, `audit_forward_predictions.py --record-health` |
| every 5 min | `healthcheck.py` |
| 06:15, 07:15, 08:15, 08:45, 09:15, 09:45, 13:10 | `backfill_iem.py --recent-days 3` + `backfill_labels.py --recent-days 3` |
| 09:00, 09:30, 10:00, 13:40, 14:40 | `collect_metar.py` (non-fatal) + `forward_score.py` |
| 09:20, 21:20 | `backfill_prices.py` |
| 14:00 | `drift_report.py --persist` |
| Monday 16:00 | `challenger_weekly.py` |
| 00:20–00:40, 06:20–06:40, 12:20–12:40, 18:20–18:40 | raw-table and catalog retention (`prune_*.py --apply`) |

```bash
# Start/update everything
docker compose --env-file .env -f docker/compose.yaml up -d --build

# Status, logs, health, shell
docker compose --env-file .env -f docker/compose.yaml ps
docker compose --env-file .env -f docker/compose.yaml logs -f app db
docker compose --env-file .env -f docker/compose.yaml exec app python scripts/healthcheck.py --no-alert
docker compose --env-file .env -f docker/compose.yaml exec app sh

# Stop; volumes (database and artifacts) are preserved
docker compose --env-file .env -f docker/compose.yaml down
# Delete the database and artifacts too (destructive)
docker compose --env-file .env -f docker/compose.yaml down -v
```

The app uses `DOCKER_DATABASE_URL` when set; otherwise Compose builds it from `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB`. `POSTGRES_PASSWORD` has no built-in default: Compose fails until it is set in `.env`. `.env.example` ships the development value `polyweather`; change it before exposing a host. The host/systemd value `DATABASE_URL` is ignored by Compose. Postgres is published only on `127.0.0.1:5433` for local tools. Compose keeps data in the `polyweather_pg`, `polyweather_artifacts` and `polyweather_runtime` volumes (Docker prefixes them with the Compose project name).

Backups use the `backup` service image (`docker/backup.sh`): a daily `pg_dump -Fc`
plus an artifacts tarball, written to `BACKUP_HOST_DIR` (a host bind mount outside
the Compose volumes, so `down -v` keeps them). `BACKUP_KEEP` (default 7) dumps are
kept. Each run writes `data_health.db_backup`; the healthcheck pages when the last
good dump is older than 26 h or the last run failed.

The single backup producer is `polyweather-backup.timer` (see the systemd section
below); enable it even when the rest of the stack runs in Docker. The service has
the `loop-backup` profile, so `up -d` does not start it. Its in-container loop
(daily at `BACKUP_HOUR_UTC`, default 3) is only for hosts without user systemd:
start it with `--profile loop-backup` and keep the timer disabled. Running both
writes duplicate dumps and races on `data_health.db_backup`.

For the loop profile, create the default directory once, owned by the uid the
container runs as (10001, the app user that owns the artifacts):

```bash
sudo install -d -o 10001 -g 10001 -m 0750 /var/backups/polyweather
```

Verify the newest timer dump restores into a scratch database (production is
untouched). Point the run at the timer's directory and uid:

```bash
BACKUP_HOST_DIR=$HOME/.local/share/polyweather/backups BACKUP_UID=$(id -u) BACKUP_GID=$(id -g) \
  docker compose --env-file .env -f docker/compose.yaml run --rm backup --verify
```

Restore a dump into the live database (destructive; stop `app` first; use the same
`BACKUP_HOST_DIR`/`BACKUP_UID`/`BACKUP_GID` as above):

```bash
docker compose --env-file .env -f docker/compose.yaml stop app
BACKUP_HOST_DIR=$HOME/.local/share/polyweather/backups BACKUP_UID=$(id -u) BACKUP_GID=$(id -g) \
  docker compose --env-file .env -f docker/compose.yaml run --rm --entrypoint pg_restore backup \
  -d polyweather --clean --if-exists --no-owner /backups/polyweather-<stamp>.dump
```

Unlike systemd timers, the in-container scheduler does not replay missed jobs after downtime. The scripts are idempotent and the label/score jobs run several times per day; a missed one-shot waits for its next window. Use user systemd below if exact `Persistent=true` catch-up is required.

The Docker runtime has **no per-job failure hook**. `supercronic` has no on-failure
command, and a supervisord event listener would need an extra long-running
program inside the container, so a failed one-shot is visible only in
`docker compose logs` and, indirectly, through the every-5-minute healthcheck:
that alerts on stale `data_health` rows and on `wss`/`wss_book`/`prune_<table>`
freshness, not on the failed unit itself. Run the systemd runtime when per-job
failure alerting is required.

## systemd (user)

Units in `deploy/systemd/`: `polyweather.target` groups the complete paper/shadow automation; `polyweather-db.service` (Postgres at boot), `polyweather-collector.service`, `polyweather-wss.service`, `polyweather-prune.timer` (every 6 h; one oneshot job that prunes raw WSS L2 rows older than 30 h, raw quote ticks and forward trade ticks older than 8 days, REST books and catalog vintages older than 30 days; `TimeoutStartSec=4h` covers a first-run backlog; each applied table records its own `data_health.prune_<table>` row; `data_api_trades`/`data_api_activity` are a permanent research corpus and are not pruned), `polyweather-shadow-scheduler.service`, `polyweather-nowcast.timer` (every 10 min), `polyweather-forward-audit.timer` (every 15 min), `polyweather-labels.timer` (06:15, 07:15, 08:15, 08:45, 09:15, 09:45 and 13:10 UTC; IEM + labels; early runs are provisional, and 09:15/09:45 are IEM-lag retries), `polyweather-forward-score.timer` (09:00, 09:30, 10:00, 13:40 and 14:40 UTC; each run refreshes AWC first, so 09:00 can use the ~08:53 post-close report; 09:30/10:00 retry IEM/labels; persists `artifacts/forward/latest.json` + `data_health.forward_score`), `polyweather-prices.timer` (09:20 and 21:20 UTC; refreshes `price_history`), `polyweather-dashboard.timer` (every 15 min; writes `artifacts/dashboard/latest.html` + `.json`), `polyweather-challenger.timer` (weekly, Monday 16:00 UTC), `polyweather-drift.timer` (daily, 14:00 UTC; persists snapshot, writes `artifacts/drift/latest.json` and updates `data_health.drift_snapshot`, warning after 36 h) and `polyweather-health.timer` (every 5 min). The weekly job runs 4 h after the 12:00 UTC daily refresh so as not to score stale labels; its healthcheck is optional until the first run so as not to alert on a clean deploy. The installer replaces `@PROJECT_DIR@` with the real checkout and writes to `~/.config/systemd/user`:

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

`polyweather-backup.timer` runs `docker compose run --rm backup --once` daily at 03:10 UTC (`Persistent=true` catches up a missed run). It is the only backup producer: the compose `backup` loop stays behind the `loop-backup` profile. With the Docker runtime, enable just the timer: `systemctl --user enable --now polyweather-backup.timer`. It writes to `~/.local/share/polyweather/backups` as the invoking user, so no sudo is needed, and reads `artifacts/` from the project directory because the systemd runtime does not use the compose artifacts volume.

### Epsilon-floored challenger track (enabled)

`scripts/nowcast_intraday.py --challenger-floor 0.001` is the only switch for
the epsilon-floored challenger, and both runtimes pass it: the every-10-minute
`nowcast_intraday.py --once --challenger-floor 0.001` cron entry (Docker) and
the `polyweather-nowcast.service` ExecStart (systemd), which keeps its
`--forward-lock` manifest argument. A deployment therefore persists three
tracks at each cutoff: the live artifact, the locked primary and the
challenger. The locked primary is unchanged: the flag adds a third track and
never edits the manifest, the live artifact or the primary run.

While it runs, the scheduler registers one extra `metar_nowcast_epsilon_floor`
version per live nowcast version (about one per day), writes one artifact file
per version under `artifacts/models`, and persists one additional prediction run
per station and target with no shadow fills. Those runs never join the forward
lock: no `docs/forward-lock-*.json` lists them and
`evaluate_predictions.py --forward-lock` discards them. They are scored by
`challenger_weekly.py` and `evaluate_predictions.py --aggregate`, so the track
accumulates forward evidence without touching the blind epoch; no promotion
path exists for it.

Reverting is deploying the command without the flag in both runtime commands;
already registered versions and rows stay readable and keep being scored. The
flag stays a human decision: it adds registered versions and persisted runs to
the live database, and removing it stops the forward evidence it accumulates.

`deploy/install-systemd.sh --enable` installs the units, disables legacy per-unit boot symlinks, enables the target and restarts it so changed unit files apply; it tries `loginctl enable-linger "$USER"` so it survives logout/reboot. With no webhook configured the healthcheck sends nothing; with a webhook, repeated alerts are grouped for 900 s and recovery is notified once. The target runs paper/shadow only; there are no live orders.

### Failure alerts

Every `.service` unit in `deploy/systemd/` declares `OnFailure=polyweather-alert@%N.service`,
so a unit that fails starts the templated `polyweather-alert@.service` with the
failed unit name. That unit runs `scripts/alert_unit_failure.py`, which posts
`unit <name> failed` through the same healthcheck webhook and alert code
(`ALERT_WEBHOOK_URL`): same Slack/Discord payload, and deduplication per unit, so
a repeated failure of one unit is reminded at most once an hour and a second
failing unit is never hidden by the first. State lives under `ALERT_UNIT_STATE`
(default `.runtime/unit_alerts/<unit>.json`); with no webhook configured the
hook is a no-op and the failure stays visible in
`systemctl --user list-units --failed` and `journalctl --user -u <unit>`. A
webhook delivery error exits 2 (both when the alert code raises and when it
reports the failure in its result), so the alert unit also shows as failed
instead of a failed delivery passing as handled.

Freshness thresholds that matter after the collector and retention work: rows
are change-gated (no heartbeat), so `wss` pages **critical after 900 s** and
`wss_book` **warns after 900 s** without a row. Each pruned table records its
own `prune_<table>` row, which warns after **13 h** (two missed 6 h runs), so a
failing pruner cannot hide behind another's success. A run that skipped a table
because another run held its advisory lock records no row for it, so a job that
never completes its work shows up as stale instead of as success.
