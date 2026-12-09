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

- `main` is always releasable: every push runs CI (commit messages, lint,
  tests with Postgres, frontend build, Docker image and crontab checks).
- Each user-visible change adds a line under `## [Unreleased]` in
  `CHANGELOG.md` in the same commit or pull request, using the sections
  `Added`, `Changed`, `Fixed`, `Removed`, `Security`, `Notes`.
- Commits and pull request titles follow
  [the commit message rules](../CONTRIBUTING.md#commit-messages); CI enforces
  them.
- Tags are annotated `vX.Y.Z`, immutable and never moved or reused. Fix
  forward with a new PATCH release.

## What a release contains

The GitHub Release is generated, never written by hand, so every release has
the same shape:

| Part | Source |
|---|---|
| Title `vX.Y.Z: <name>` | the tag annotation (`git tag -a vX.Y.Z -m "<name>"`) |
| Summary and sections | the `## [X.Y.Z] - YYYY-MM-DD` section of `CHANGELOG.md` |
| Upgrade and changelog links | `scripts/release_notes.py` |
| Merged pull requests, new contributors, compare link | GitHub generated notes, grouped by `.github/release.yml` labels |
| Wheel and sdist | `uv build` in the release workflow |

A version section starts with one or two sentences saying what the release is
about, then the Keep a Changelog sections. Add `### Upgrade notes` whenever an
operator must act: a migration that drops data, a renamed or new required
setting, a removed command. Each bullet says what changed for the user, not
how the code changed.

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

# 3. In CHANGELOG.md, move the Unreleased entries into
#    "## [X.Y.Z] - YYYY-MM-DD", add the summary sentence (and Upgrade notes),
#    leave an empty "## [Unreleased]" above it, and update the compare links.
make release-notes VERSION=X.Y.Z   # preview the release body
git add pyproject.toml uv.lock CHANGELOG.md
git commit -m "chore(release): vX.Y.Z"
git push origin main

# 4. When CI on that commit is green, tag it with a short release name.
git tag -a vX.Y.Z -m "Short release name"
git push origin vX.Y.Z
```

Pushing the tag runs `.github/workflows/release.yml`: it checks that the tag
matches `pyproject.toml`, runs lint and tests, builds the packages, and
publishes the release. Watch it with `gh run watch` and check the result with
`gh release view vX.Y.Z`. If the workflow fails before publishing, fix forward
on `main` and release the next PATCH; never move the tag.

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

`main` is protected: CI jobs `commits`, `test`, `frontend` and `docker` must pass, force
pushes and deletion are blocked, and history must be linear. Pull requests are
squash-merged only. Secret scanning with push protection, Dependabot security
updates and private vulnerability reporting are enabled.

## Automation

Releases stay manual while the project has one maintainer. When outside
contributions make that a bottleneck, adopt release-please: it builds release
pull requests from Conventional Commits and the `Unreleased` section without
changing these rules.
