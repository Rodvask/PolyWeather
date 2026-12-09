# Releasing PolyWeather

PolyWeather uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) and
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Releases are cut by a
maintainer by hand; every merged change already lives on `main`.

## Version policy

| Change | Version | Examples |
|---|---|---|
| Bug fix, docs, tests, no intended behavior change | PATCH | parser fix, dashboard layout fix |
| Feature, strategy behavior, configuration, migration, or pre-1.0 breaking change | MINOR | new entry rule, new engine setting, new table |
| Stable configuration, schema or API contract broken after 1.0 | MAJOR | renamed `ENGINE_*` variable after 1.0 |

Before `1.0.0`, `MINOR` may contain breaking changes; say so in the changelog
under **Changed** or **Removed**. `1.0.0` means the `ENGINE_*` configuration,
database schema and admin API are stable enough to promise compatibility.

## Day-to-day rules

- `main` is always releasable: every push runs CI (lint, tests with Postgres,
  frontend build, Docker image and crontab checks).
- Each user-visible change adds a line under `## [Unreleased]` in
  `CHANGELOG.md` in the same commit or pull request, using the sections
  `Added`, `Changed`, `Fixed`, `Removed`, `Security`, `Notes`.
- Commits and pull request titles use Conventional Commits; `!` marks a
  breaking change.
- Tags are annotated `vX.Y.Z`, immutable and never moved or reused. Fix
  forward with a new PATCH release.

## Release checklist

```bash
# 1. Start from a green, up-to-date, clean main.
git switch main
git pull --ff-only
git status --short            # must be empty
make check

# 2. Bump the version (updates pyproject.toml and uv.lock).
uv version --bump minor       # or: --bump patch
uv version                    # confirm X.Y.Z

# 3. In CHANGELOG.md, rename "## [Unreleased]" content into
#    "## [X.Y.Z] - YYYY-MM-DD", leave an empty "## [Unreleased]" above it,
#    and update the compare links at the bottom.
git add pyproject.toml uv.lock CHANGELOG.md
git commit -m "chore(release): vX.Y.Z"

# 4. Verify the exact commit from a clean checkout, not the working tree.
git worktree add --detach /tmp/polyweather-release HEAD
(cd /tmp/polyweather-release && uv sync --frozen --extra dev --python 3.13 \
  && uv run ruff check . && uv run pytest -q && uv build \
  && mkdir -p /tmp/polyweather-dist && cp dist/* /tmp/polyweather-dist/)
git worktree remove /tmp/polyweather-release

# 5. Tag and push the commit and tag together.
git tag -a vX.Y.Z -m "PolyWeather vX.Y.Z"
git push origin main --follow-tags

# 6. Wait for CI on the release commit.
gh run watch "$(gh run list --commit "$(git rev-parse HEAD)" --workflow CI \
  --limit 1 --json databaseId --jq '.[0].databaseId')" --exit-status

# 7. Publish the GitHub Release with this version's changelog section.
awk -v v="X.Y.Z" 'BEGIN{p=0} $0 ~ "^## \\[" v "\\]"{p=1;next} p && /^## \[/{exit} p' \
  CHANGELOG.md > /tmp/polyweather-release-notes.md
gh release create vX.Y.Z --verify-tag --title "vX.Y.Z" \
  --notes-file /tmp/polyweather-release-notes.md /tmp/polyweather-dist/*
gh release view vX.Y.Z
```

## Deploying a release

The reference deployment is Docker Compose (`docs/DEPLOYMENT.md`):

```bash
git pull --ff-only
make docker-up      # rebuilds the image; migrations apply on start
make docker-health
```

Migrations run automatically and can drop data (for example `0035`); take a
`pg_dump` before deploying a release whose changelog lists a migration under
**Removed**.

## Hotfix

Fix the bug on `main` with the smallest change and a PATCH changelog entry,
then release from `main` with `--bump patch`. `main` requires a linear
history, so a fix first made on a branch from the released tag is
cherry-picked, never merged:

```bash
git switch -c hotfix/vX.Y.Z+1 vX.Y.Z
# fix + test + changelog, commit
git switch main && git cherry-pick hotfix/vX.Y.Z+1
# then follow the release checklist with --bump patch
```

## Repository settings

`main` is protected: CI jobs `test`, `frontend` and `docker` must pass, force
pushes and deletion are blocked, and history must be linear. Pull requests are
squash-merged only. Secret scanning with push protection, Dependabot security
updates and private vulnerability reporting are enabled.

## Automation

Releases stay manual while the project has one maintainer. When outside
contributions make that a bottleneck, adopt release-please: it builds release
pull requests from Conventional Commits and the `Unreleased` section without
changing these rules.
