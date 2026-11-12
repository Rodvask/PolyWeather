#!/bin/sh
# Apply migrations, then hand PID 1 to supervisord through tini.
set -eu

cd /app

if [ "${POLYWEATHER_SKIP_MIGRATE:-0}" != "1" ]; then
    attempt=1
    retries="${POLYWEATHER_MIGRATE_RETRIES:-10}"
    until /app/.venv/bin/python scripts/migrate.py; do
        if [ "$attempt" -ge "$retries" ]; then
            echo "database migration failed after ${attempt} attempts" >&2
            exit 1
        fi
        attempt=$((attempt + 1))
        sleep 2
    done
fi

exec /app/.venv/bin/supervisord -c /etc/polyweather/supervisord.conf
