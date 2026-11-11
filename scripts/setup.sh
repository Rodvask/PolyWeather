#!/usr/bin/env bash
# One-command local bootstrap: env file, Postgres, Python deps and migrations.
# Idempotent. It does not enable systemd units; run `make services` for that.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$ROOT/docker/compose.yaml"
SKIP_DB=0
SKIP_DEPS=0

usage() {
  cat <<'EOF'
usage: scripts/setup.sh [--skip-db] [--skip-deps]

  --skip-db    use an existing Postgres instead of starting docker compose db
  --skip-deps  do not install/update the Python environment
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-db) SKIP_DB=1 ;;
    --skip-deps) SKIP_DEPS=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

cd "$ROOT"

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "created .env from .env.example"
fi

# .env uses shell-compatible KEY=VALUE lines. Export it for migrations and the
# Makefile targets that invoke setup.
set -a
# shellcheck disable=SC1091
. ./.env
set +a

export DATABASE_URL="${DATABASE_URL:-postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather}"

if [[ "$SKIP_DEPS" -eq 0 ]]; then
  if command -v uv >/dev/null 2>&1; then
    echo "installing Python dependencies with uv"
    uv sync --extra dev
  else
    echo "uv not found; falling back to venv + pip"
    if [[ -x .venv/bin/python ]]; then
      .venv/bin/python - <<'PY'
import sys

if not ((3, 13) <= sys.version_info[:2] < (3, 15)):
    raise SystemExit(
        f"existing .venv uses Python {sys.version.split()[0]}; "
        "PolyWeather requires 3.13-3.14 (remove .venv and rerun setup)"
    )
PY
    else
      python3 - <<'PY'
import sys

if not ((3, 13) <= sys.version_info[:2] < (3, 15)):
    raise SystemExit(
        f"PolyWeather requires Python 3.13-3.14; found {sys.version.split()[0]}"
    )
PY
      python3 -m venv .venv
    fi
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -e '.[dev]'
  fi
fi

if [[ ! -x .venv/bin/python ]]; then
  echo "missing .venv/bin/python; run without --skip-deps or install the project with uv" >&2
  exit 1
fi

.venv/bin/python - <<'PY'
import sys

if not ((3, 13) <= sys.version_info[:2] < (3, 15)):
    raise SystemExit(
        f"PolyWeather requires Python 3.13-3.14; found {sys.version.split()[0]}"
    )
PY

if [[ "$SKIP_DB" -eq 0 ]]; then
  if ! command -v docker >/dev/null 2>&1; then
    echo "docker is required for the local database; install Docker or use --skip-db" >&2
    exit 1
  fi
  if ! docker compose version >/dev/null 2>&1; then
    echo "docker compose is required for the local database" >&2
    exit 1
  fi

  echo "starting Postgres"
  docker compose -f "$COMPOSE_FILE" up -d db

  healthy=0
  for _ in $(seq 1 60); do
    status="$(docker inspect --format \
      '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
      polyweather-db 2>/dev/null || true)"
    if [[ "$status" == "healthy" ]]; then
      healthy=1
      break
    fi
    if [[ "$status" == "exited" || "$status" == "dead" ]]; then
      break
    fi
    sleep 1
  done
  if [[ "$healthy" -ne 1 ]]; then
    docker compose -f "$COMPOSE_FILE" logs --tail=50 db >&2 || true
    echo "Postgres did not become healthy" >&2
    exit 1
  fi
fi

echo "applying database migrations"
.venv/bin/python scripts/migrate.py

cat <<EOF

PolyWeather is ready.

  make run        # run collectors in the foreground
  make services   # Linux/systemd: install and enable the automated timers
  make health     # after the first collector/scheduler cycle

No live orders are placed by default.
EOF
