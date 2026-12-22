#!/bin/sh
# PolyWeather Postgres backup, run by the `backup` compose service
# (postgres:16-alpine, so pg_dump/pg_restore match the server version).
#
#   backup.sh                loop: back up now if the newest dump is over a day
#                            old, then daily at BACKUP_HOUR_UTC
#   backup.sh --once         one backup; non-zero exit on failure
#   backup.sh --verify       restore the newest dump into a scratch database,
#                            check it, drop the scratch database
#
# Connection: PGHOST/PGUSER/PGPASSWORD/PGDATABASE. Each backup writes
# data_health.db_backup: ok with the dump time, or error keeping the last good
# dump time, so the healthcheck reports both stale and failed backups.
set -eu

BACKUP_DIR=${BACKUP_DIR:-/backups}
BACKUP_KEEP=${BACKUP_KEEP:-7}
BACKUP_HOUR_UTC=${BACKUP_HOUR_UTC:-3}
BACKUP_SCHEMA_WAIT_ATTEMPTS=${BACKUP_SCHEMA_WAIT_ATTEMPTS:-60}
VERIFY_DB=polyweather_restore_check

case $BACKUP_KEEP in '' | *[!0-9]* | 0)
    echo "backup: BACKUP_KEEP must be a positive integer" >&2
    exit 2
    ;;
esac
case $BACKUP_HOUR_UTC in '' | *[!0-9]*)
    echo "backup: BACKUP_HOUR_UTC must be 0-23" >&2
    exit 2
    ;;
esac
if [ "$BACKUP_HOUR_UTC" -gt 23 ]; then
    echo "backup: BACKUP_HOUR_UTC must be 0-23" >&2
    exit 2
fi
case $BACKUP_SCHEMA_WAIT_ATTEMPTS in '' | *[!0-9]* | 0)
    echo "backup: BACKUP_SCHEMA_WAIT_ATTEMPTS must be a positive integer" >&2
    exit 2
    ;;
esac

umask 077
mkdir -p "$BACKUP_DIR"

record_health() {
    # ok: last_ts = dump time. error: status only, last_ts keeps the last good dump.
    if [ "$1" = ok ]; then
        last_ts='now()'
        update='last_ts = EXCLUDED.last_ts, status = '"'ok'"', updated_at = now()'
    else
        last_ts='NULL'
        update='status = '"'error'"', updated_at = now()'
    fi
    psql -X -q -v ON_ERROR_STOP=1 -c "INSERT INTO data_health (source, last_ts, lag_s, status, updated_at) VALUES ('db_backup', $last_ts, NULL, '$1', now()) ON CONFLICT (source) DO UPDATE SET $update" \
        || echo "backup: cannot record data_health.db_backup" >&2
}

rotate() {
    # $1 = name prefix, $2 = suffix. Names embed a sortable UTC stamp, so a
    # reverse name sort is newest-first; everything past BACKUP_KEEP is removed.
    find "$BACKUP_DIR" -maxdepth 1 -type f -name "$1-*$2" | sort -r \
        | tail -n "+$((BACKUP_KEEP + 1))" | while read -r old; do
            rm -f -- "$old"
        done
}

backup_once() {
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    dump="$BACKUP_DIR/polyweather-$stamp.dump"
    started=$(date -u +%s)
    # Work under .partial names: rotation and restores only ever see complete,
    # listable dumps.
    if ! pg_dump -Fc -f "$dump.partial"; then
        rm -f -- "$dump.partial"
        echo "backup: pg_dump failed" >&2
        record_health error
        return 1
    fi
    if ! pg_restore --list "$dump.partial" >/dev/null; then
        rm -f -- "$dump.partial"
        echo "backup: dump is not a readable archive" >&2
        record_health error
        return 1
    fi
    mv -- "$dump.partial" "$dump"
    rotate polyweather .dump
    record_health ok
    echo "backup: ok dump=$dump bytes=$(wc -c <"$dump") seconds=$(($(date -u +%s) - started)) keep=$BACKUP_KEEP"
}

verify_restore() {
    dump=$(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'polyweather-*.dump' | sort -r | head -n 1)
    if [ -z "$dump" ]; then
        echo "backup: no polyweather dump to verify" >&2
        return 1
    fi
    psql -X -q -d postgres -c "DROP DATABASE IF EXISTS $VERIFY_DB" \
        -c "CREATE DATABASE $VERIFY_DB"
    # Drop the scratch database on every exit path after this point.
    trap 'psql -X -q -d postgres -c "DROP DATABASE IF EXISTS $VERIFY_DB" >/dev/null' EXIT
    pg_restore --no-owner --exit-on-error -d "$VERIFY_DB" "$dump"
    tables=$(psql -X -At -d "$VERIFY_DB" -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
    cycles=$(psql -X -At -d "$VERIFY_DB" -c "SELECT count(*) FROM engine_cycles")
    metars=$(psql -X -At -d "$VERIFY_DB" -c "SELECT count(*) FROM metar_reports")
    if [ "$cycles" -eq 0 ] || [ "$metars" -eq 0 ]; then
        echo "backup: restore check failed tables=$tables engine_cycles=$cycles metar_reports=$metars" >&2
        return 1
    fi
    echo "backup: restore ok dump=$dump tables=$tables engine_cycles=$cycles metar_reports=$metars"
}

case "${1:-}" in
    --once) backup_once; exit $? ;;
    --verify) verify_restore; exit $? ;;
    "") ;;
    *) echo "usage: backup.sh [--once|--verify]" >&2; exit 2 ;;
esac

# Compose starts the app's migrations and this loop together on a fresh
# database. Wait for migrations so the catch-up dump has the schema and can
# record data_health; if migrations are delayed, exit so Compose restarts us.
wait_for_schema() {
    attempts=0
    until psql -X -q -At -c "SELECT to_regclass('public.data_health') IS NOT NULL" 2>/dev/null | grep -qx t; do
        attempts=$((attempts + 1))
        if [ "$attempts" -ge "$BACKUP_SCHEMA_WAIT_ATTEMPTS" ]; then
            echo "backup: waiting for migrations; data_health table is missing" >&2
            return 1
        fi
        sleep 2
    done
}
wait_for_schema || exit 1

# A daily run missed while the container was down is caught up at start.
if [ -z "$(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'polyweather-*.dump' -mmin -1440)" ]; then
    backup_once || true
fi
while :; do
    now=$(date -u +%s)
    next=$((now - now % 86400 + BACKUP_HOUR_UTC * 3600))
    if [ "$next" -le "$now" ]; then next=$((next + 86400)); fi
    sleep $((next - now))
    # A failure is recorded in data_health; keep the loop running for tomorrow.
    backup_once || true
done
