SHELL := /bin/bash
PY := .venv/bin/python
COMPOSE_FILES := -f docker/compose.yaml
ifneq (,$(wildcard docker/compose.btl.yaml))
COMPOSE_FILES += -f docker/compose.btl.yaml
endif
COMPOSE := docker compose --env-file .env $(COMPOSE_FILES)
LOAD_ENV := set -a; if [ -f .env ]; then . ./.env; fi; set +a;

.DEFAULT_GOAL := help

.PHONY: help setup install start db up migrate run collect nowcast shadow audit leakage gate drift dashboard relative markouts execution capacity shadow-marks health services status stop restart verify-units test lint format check logs down docker-up docker-build docker-down docker-logs docker-health docker-shell docker-migrate web admin

help:
	@printf '%s\n' \
	  'PolyWeather targets:' \
	  '  make setup      Install dependencies, start Postgres, apply migrations' \
	  '  make start      Linux: setup + install/enable systemd automation' \
	  '  make docker-up  Build and start the complete Docker app + Postgres stack' \
	  '  make docker-logs Follow app and database logs' \
	  '  make docker-health Check app freshness inside the container' \
	  '  make db         Start only the local Postgres container (development)' \
	  '  make up         Start Postgres and print the next step (development)' \
	  '  make migrate    Apply pending database migrations' \
	  '  make run        Run all public-data collectors in the foreground' \
	  '  make collect    Run one collector cycle and exit' \
	  '  make nowcast    Run one intraday nowcast tick' \
	  '  make shadow     Run one daily shadow cycle' \
	  '  make shadow-marks Report indicative marks for open paper positions (ARGS for options)' \
	  '  make audit      Audit forward primary coverage' \
	  '  make leakage    Audit persisted predictions for point-in-time leakage' \
	  '  make gate       Evaluate all Gate G1 criteria' \
	  '  make drift      Report residual drift and nowcast scope (ARGS for options)' \
	  '  make dashboard  Render the static operations dashboard' \
	  '  make web        Build the React admin console' \
	  '  make admin      Serve the admin console on 127.0.0.1:8080' \
	  '  make relative   Rank YES_k + NO_j pairs for RUN_ID=<id>' \
	  '  make markouts   Report 1/5/60m post-fill markouts (ARGS for options)' \
	  '  make execution  Compare maker/taker entries on stored books (ARGS for options)' \
	  '  make capacity   Report L2 capacity and book gaps (ARGS for options)' \
	  '  make health     Check freshness (after the first collection cycle)' \
	  '  make services   Install and enable the Linux systemd automation target' \
	  '  make status     Show the automation target, timers and health' \
	  '  make stop       Stop all PolyWeather user units' \
	  '  make restart    Restart all PolyWeather user units' \
	  '  make verify-units Validate systemd unit syntax and dependencies' \
	  '  make test       Run the test suite' \
	  '  make lint       Run ruff check' \
	  '  make format     Format the code with ruff' \
	  '  make check      Run lint and tests' \
	  '  make logs       Follow the main systemd services' \
	  '  make down       Stop the Docker app + Postgres stack (volumes are kept)' \

setup:
	./scripts/setup.sh

install: setup

start: setup services
	@printf '%s\n' 'PolyWeather is running under systemd. Check `make health` after the first collector/scheduler cycle.'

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
	@printf '%s\n' 'Postgres is up. Run `make services` for automation or `make run` for collectors.'

migrate:
	@$(LOAD_ENV) $(PY) scripts/migrate.py

run:
	@$(LOAD_ENV) $(PY) scripts/collector_loop.py

collect:
	@$(LOAD_ENV) $(PY) scripts/collector_loop.py --once

nowcast:
	@$(LOAD_ENV) $(PY) scripts/nowcast_intraday.py --once

shadow:
	@$(LOAD_ENV) $(PY) scripts/shadow_scheduler.py --once

shadow-marks:
	@$(LOAD_ENV) $(PY) scripts/shadow_marks.py $(ARGS)

audit:
	@$(LOAD_ENV) $(PY) scripts/audit_forward_predictions.py --record-health

leakage:
	@$(LOAD_ENV) $(PY) scripts/leakage_audit.py

gate:
	@$(LOAD_ENV) $(PY) scripts/gate_g1.py --live-gamma

drift:
	@$(LOAD_ENV) $(PY) scripts/drift_report.py $(ARGS)

dashboard:
	@$(LOAD_ENV) $(PY) scripts/ops_dashboard.py --hours 24

web:
	cd web/admin && npm ci --no-audit --no-fund && npm run build

admin:
	@$(LOAD_ENV) $(PY) scripts/admin_server.py

relative:
	@test -n "$(RUN_ID)" || { echo "RUN_ID is required"; exit 2; }
	@$(LOAD_ENV) $(PY) scripts/relative_value_report.py --run-id $(RUN_ID)

markouts:
	@$(LOAD_ENV) $(PY) scripts/markout_report.py $(ARGS)

execution:
	@$(LOAD_ENV) $(PY) scripts/execution_style_report.py $(ARGS)

capacity:
	@$(LOAD_ENV) $(PY) scripts/capacity_report.py $(ARGS)

health:
	@$(LOAD_ENV) $(PY) scripts/healthcheck.py

services:
	./deploy/install-systemd.sh --enable

status:
	@systemctl --user is-enabled polyweather.target
	@systemctl --user list-timers 'polyweather-*' --all
	@systemctl --user --no-pager status polyweather.target polyweather-db.service \
	  polyweather-collector.service polyweather-wss.service polyweather-shadow-scheduler.service || true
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

logs:
	journalctl --user -u polyweather-collector.service -u polyweather-wss.service \
	  -u polyweather-shadow-scheduler.service -f

down:
	$(COMPOSE) down

docker-logs:
	$(COMPOSE) logs -f app db
