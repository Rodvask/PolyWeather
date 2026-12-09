# Contributing

Thanks for helping PolyWeather. The project is an observation-driven trading
engine that is paper by default. Live trading exists only behind
`ENGINE_MODE=live` plus `ENGINE_LIVE_CONFIRM=I-UNDERSTAND-REAL-MONEY`. Do not
weaken that gate or make live the default.

## Setup

Requirements: Git, Docker with Compose, and Python 3.13-3.14. `uv` is optional;
the setup script falls back to `venv` + `pip`.

```bash
cp .env.example .env
make setup
make test
```

`make setup` is idempotent: it starts the local Postgres on `127.0.0.1:5433`,
installs dependencies, and applies migrations. It never overwrites an existing
`.env`.

## Checks before a pull request

```bash
make lint
make test
```

The integration tests under `tests/test_storage.py` use `TEST_DATABASE_URL` when
it is set and are skipped otherwise. For a full local run:

```bash
TEST_DATABASE_URL=postgresql://polyweather:<password>@127.0.0.1:5433/polyweather_test \
  make test
```

Create the test database once if needed:

```bash
docker compose -f docker/compose.yaml exec db \
  createdb -U polyweather polyweather_test
```

## Design rules

- **Point-in-time:** a feature may not use data observed after the decision
  timestamp. Do not backfill quotes with later snapshots or current Gamma
  prices.
- **One settlement spec:** use the same `SettlementSpec` for backtests and live
  inference.
- **No silent fallbacks:** missing data stays missing or is explicitly marked
  stale; it is never replaced by a plausible value.
- **Paper by default:** keep paper as the default mode. Live execution requires
  `ENGINE_MODE=live`, the explicit confirmation and wallet credentials.
- **Tests:** add focused tests for behavior, boundaries, and error paths. Do not
  pin incidental wording or duplicate existing coverage.

## Branches and commits

- Work on a branch (`feat/short-name`, `fix/short-name`) and open a pull
  request against `main`. Maintainers may push small, CI-verified changes to
  `main` directly.
- Use Conventional Commits (`feat(scope): ...`, `fix(scope): ...`,
  `docs: ...`, `chore: ...`; `!` for breaking changes). Pull requests are
  squash-merged, so the title must follow the same format.
- Add a line under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for every
  user-visible change.
- Write everything in English: code, comments, UI copy and docs.

Before pushing:

```bash
make check
git diff --check
git status --short
```

Stage only files that belong to the change and leave the tree clean. CI must
be green before a change is considered done.

## Secrets and host-specific files

Never commit `.env`, API keys, wallet keys or `.runtime/`. Public data
collection needs no credentials; alert webhooks and wallets stay in `.env`.
Deployment details that belong to one host (its domain, other sites behind the
same Caddy, extra Docker networks) go in untracked `docker/sites/*.caddy` and
`docker/compose.local.yaml` files; see [docker/sites/README.md](docker/sites/README.md).

## Pull requests

Keep changes scoped, explain the behavioral change and the verification
command, and update the relevant Markdown document when a contract or
operational workflow changes. Releases follow
[docs/RELEASING.md](docs/RELEASING.md). By contributing you agree that your
contribution is licensed under the MIT License.
