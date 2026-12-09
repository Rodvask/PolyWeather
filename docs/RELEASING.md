# Releasing PolyWeather

PolyWeather uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) and
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). A maintainer starts a
release with one button; the version, CHANGELOG, tag and GitHub Release are
produced by workflows. Every merged change already lives on `main`.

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

1. Check that `## [Unreleased]` in `CHANGELOG.md` reads well: it becomes the
   release notes.
2. Open **Actions → Prepare release → Run workflow** on `main` (or
   `gh workflow run prepare-release.yml -f name="Short name" -f summary="..."`)
   with:
   - **name**: short release name; the release is titled `vX.Y.Z: <name>`;
   - **summary**: one or two sentences on what the release is about;
   - **bump**: `auto` reads the Unreleased sections: only `Fixed`,
     `Security` or `Notes` is a PATCH, anything else a MINOR. Choose `major`
     explicitly;
   - **dry_run**: shows the version, the CHANGELOG diff and the release body in
     the run summary without changing anything.
3. The workflow opens a `chore(release): vX.Y.Z` pull request that bumps
   `pyproject.toml` and `uv.lock` and moves the Unreleased entries into
   `## [X.Y.Z] - YYYY-MM-DD`, and starts CI on it. Add `### Upgrade notes` or
   edit the notes on that branch if needed.
4. Squash-merge it when CI is green. `tag-release.yml` tags the merge commit
   `vX.Y.Z` with the release name and calls `release.yml`, which checks that
   the tag matches `pyproject.toml`, runs lint and tests, builds the packages
   and publishes the release. Check it with `gh release view vX.Y.Z`.

If the release workflow fails before publishing, fix forward on `main` and
release the next PATCH; never move the tag.

### By hand

The workflows only automate these steps; without them a release is:

```bash
git switch main && git pull --ff-only && make check
uv version --bump minor                   # or: --bump patch
# Move the Unreleased entries into "## [X.Y.Z] - YYYY-MM-DD" with a summary
# (scripts/prepare_release.py does this) and update the compare links.
make release-notes VERSION=X.Y.Z          # preview the release body
git commit -am "chore(release): vX.Y.Z" -m "Release-Name: Short release name"
git push origin main                      # tag-release.yml tags and publishes
```

A tag pushed by hand (`git tag -a vX.Y.Z -m "Short release name"`,
`git push origin vX.Y.Z`) also publishes through `release.yml`.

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

| Workflow | Trigger | Does |
|---|---|---|
| `prepare-release.yml` | Run workflow (manual) | Bumps the version, cuts the CHANGELOG section, opens the release pull request and dispatches CI on it |
| `tag-release.yml` | `chore(release): vX.Y.Z` commit on `main` | Creates the annotated tag from the `Release-Name:` line and calls `release.yml` |
| `release.yml` | `vX.Y.Z` tag pushed, or called | Verifies, tests, builds and publishes the GitHub Release |

Pushes and pull requests made with `GITHUB_TOKEN` start no other workflows,
so the release pull request gets CI through `workflow_dispatch` and the tag is
published by calling `release.yml` directly. The repository setting *Allow
GitHub Actions to create and approve pull requests* must stay enabled.
release-please was not adopted: it writes the changelog from commit subjects,
while this project keeps a curated changelog with summaries and upgrade notes.
