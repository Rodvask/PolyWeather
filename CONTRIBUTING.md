# Contributing

Thanks for helping PolyWeather. The project is in development and live trading
is [not recommended for now](README.md#live-mode). It is an observation-driven
trading engine that is paper by default. Live trading exists only behind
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

The database tests use `TEST_DATABASE_URL` when it is set and are skipped
otherwise. They delete rows, so never point it at a database you want to keep.
For a full local run:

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

## Branches and pull requests

- Work on a branch (`feat/short-name`, `fix/short-name`) and open a pull
  request against `main`. Maintainers may push small, CI-verified changes to
  `main` directly.
- Pull requests are squash-merged, so the pull request title becomes the
  commit on `main` and must follow the commit message rules below.
- Add a line under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for every
  user-visible change. Label pull requests (`enhancement`, `bug`, `breaking`,
  `dependencies`, `skip-changelog`) so release notes group them.
- Write everything in English: code, comments, UI copy and docs.

Before pushing:

```bash
make check
git diff --check
git status --short
```

Stage only files that belong to the change and leave the tree clean. CI must
be green before a change is considered done.

## Commit messages

PolyWeather uses [Conventional Commits](https://www.conventionalcommits.org/).
CI checks every pushed commit and every pull request title; run `make hooks`
once to get the same check locally plus a commit template.

```text
<type>(<scope>)!: <summary>

<body: why the change was needed and what it changes for users>

BREAKING CHANGE: <what breaks and how to upgrade>
Fixes #123
```

- **type:** `feat` (new behavior), `fix` (bug fix), `perf`, `refactor` (no
  behavior change), `docs`, `test`, `build` (packaging, dependencies, Docker
  image), `ci`, `chore` (repository upkeep, releases), `revert`.
- **scope** (optional, lower case): the area touched, usually one of `engine`,
  `model`, `admin`, `wss`, `metar`, `storage`, `deploy`, `docker`, `release`,
  `deps`, `brand`, `repo`, `docs`.
- **`!`** marks a breaking change; explain it in a `BREAKING CHANGE:` footer.
- **summary:** imperative mood, starting in lower case except for proper
  names, no trailing period, at most 72 characters including the prefix. Say
  what changes, not which file.
- **body:** wrap at 72 columns; mention migrations, new settings and how the
  change was verified when that is not obvious.

Good:

```text
feat(engine): pause entries until the day is anchored
fix(admin): keep the position column visible on narrow cards
build(deps): bump httpx from 0.28.1 to 0.29.0
```

Bad: `update stuff`, `Fixed bug.`, `feat: Engine changes and dashboard and docs`.
One commit should do one thing; split unrelated changes.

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
