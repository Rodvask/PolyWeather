SHELL := /bin/bash
PY := .venv/bin/python
COMPOSE_FILES := -f docker/compose.yaml
# Host-specific overlay (extra networks, ports); untracked, see docker/sites/README.md.
ifneq (,$(wildcard docker/compose.local.yaml))
COMPOSE_FILES += -f docker/compose.local.yaml
endif
COMPOSE := docker compose --env-file .env $(COMPOSE_FILES)
LOAD_ENV := set -a; if [ -f .env ]; then . ./.env; fi; set +a;
HALT_FILE ?= .runtime/HALT

.DEFAULT_GOAL := help

.PHONY: help setup install start db up migrate engine engine-once wss halt resume reset-consensus health services status stop restart verify-units test lint format check hooks release-notes logs down docker-up docker-build docker-down docker-logs docker-health docker-shell docker-migrate web admin

help:
	@printf '%s\n' \
	  'PolyWeather targets:' \
	  '  make setup        Install dependencies, start Postgres, apply migrations' \
	  '  make start        Linux: setup + install/enable systemd automation' \
	  '  make docker-up    Build and start the complete Docker app + Postgres stack' \
	  '  make docker-logs  Follow app and database logs' \
	  '  make docker-health Check freshness inside the container' \
	  '  make db           Start only the local Postgres container (development)' \
	  '  make migrate      Apply pending database migrations' \
	  '  make engine       Run the trading engine loop (ENGINE_MODE, default paper)' \
	  '  make engine-once  Run one engine cycle and exit' \
	  '  make wss          Run the WebSocket quote/trade/L2 recorder' \
	  '  make halt         Stop new orders (creates $(HALT_FILE))' \
	  '  make resume       Allow new orders again (removes $(HALT_FILE))' \
	  '  make reset-consensus  Move the consensus brake reset to now and restart' \
	  '  make web          Build the React admin console' \
	  '  make admin        Serve the admin console on 127.0.0.1:8080' \
	  '  make health       Check METAR, quote and engine freshness' \
	  '  make services     Install and enable the Linux systemd automation target' \
	  '  make status       Show the automation target, timers and health' \
	  '  make stop         Stop all PolyWeather user units' \
	  '  make restart      Restart all PolyWeather user units' \
	  '  make verify-units Validate systemd unit syntax and dependencies' \
	  '  make test         Run the test suite' \
	  '  make lint         Run ruff check' \
	  '  make format       Format the code with ruff' \
	  '  make check        Run lint and tests' \
	  '  make hooks        Use the repo commit template and commit-msg check' \
	  '  make release-notes VERSION=X.Y.Z  Preview a GitHub Release body' \
	  '  make logs         Follow the main systemd services' \
	  '  make down         Stop the Docker app + Postgres stack (volumes are kept)' \

setup:
	./scripts/setup.sh

install: setup

start: setup services
	@printf '%s\n' 'PolyWeather is running under systemd. Check `make health` after the first engine cycle.'

docker-up:
	$(COMPOSE) up -d --build

docker-build:
	$(COMPOSE) build

docker-down:
	$(COMPOSE) down

docker-health:
	$(COMPOSE) exec app python scripts/healthcheck.py --no-alert

docker-shell:
	$(COMPOSE) exec app sh

docker-migrate:
	$(COMPOSE) exec app python scripts/migrate.py

db:
	$(COMPOSE) up -d db

up: db
	@printf '%s\n' 'Postgres is up. Run `make services` for automation or `make engine` for the engine.'

migrate:
	@$(LOAD_ENV) $(PY) scripts/migrate.py

engine:
	@$(LOAD_ENV) $(PY) scripts/engine.py

engine-once:
	@$(LOAD_ENV) $(PY) scripts/engine.py --once

wss:
	@$(LOAD_ENV) $(PY) scripts/collect_wss.py

halt:
	@mkdir -p "$(dir $(HALT_FILE))" && touch "$(HALT_FILE)" && echo "halted: no new orders until 'make resume'"

resume:
	@rm -f "$(HALT_FILE)" && echo "resumed"

reset-consensus:
	@$(PY) scripts/reset_consensus.py
	@if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx polyweather-app; then \
		echo "Restarting polyweather-app to apply the new reset time..."; \
		$(COMPOSE) up -d app; \
	else \
		echo "Restart the engine to apply the new reset time (make restart)."; \
	fi

web:
	cd web/admin && npm ci --no-audit --no-fund && npm run build

admin:
	@$(LOAD_ENV) $(PY) scripts/admin_server.py

health:
	@$(LOAD_ENV) $(PY) scripts/healthcheck.py

services:
	./deploy/install-systemd.sh --enable

status:
	@systemctl --user is-enabled polyweather.target
	@systemctl --user list-timers 'polyweather-*' --all
	@systemctl --user --no-pager status polyweather.target polyweather-db.service \
	  polyweather-engine.service polyweather-wss.service polyweather-admin.service || true
	@$(LOAD_ENV) $(PY) scripts/healthcheck.py

stop:
	systemctl --user stop polyweather.target

restart:
	systemctl --user restart polyweather.target

verify-units:
	./deploy/verify-systemd.sh

test:
	@$(LOAD_ENV) $(PY) -m pytest -q

lint:
	@$(LOAD_ENV) $(PY) -m ruff check .

format:
	@$(LOAD_ENV) $(PY) -m ruff format .

check: lint test

hooks:
	git config core.hooksPath .githooks
	git config commit.template .gitmessage
	@echo "commit-msg check and commit template enabled"

release-notes:
	@test -n "$(VERSION)" || { echo "usage: make release-notes VERSION=X.Y.Z"; exit 2; }
	@$(PY) scripts/release_notes.py "$(VERSION)"

logs:
	journalctl --user -u polyweather-engine.service -u polyweather-wss.service \
	  -u polyweather-admin.service -f

down:
	$(COMPOSE) down

docker-logs:
	$(COMPOSE) logs -f app db
