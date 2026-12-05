# Releasing PolyWeather

PolyWeather uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) for
the application and keeps model artifacts versioned separately.

## Version policy

Application versions are `MAJOR.MINOR.PATCH`:

| Change | Version | Examples |
|---|---|---|
| Bug fix, docs, tests, no intended behavior change | PATCH | parser fix, typing, corrected command |
| Feature, data source, model/strategy behavior, migration, or pre-1.0 breaking change | MINOR | new collector, new model, changed signal |
| Stable public API/config contract broken | MAJOR | config/schema/API change after 1.0 |

Before `1.0.0`, `MINOR` may contain breaking changes. Use `1.0.0` only when the
configuration/API contract and the paper/shadow workflow are stable enough to
promise compatibility.

Do not use the application version for model identity. Model artifacts use
their own immutable names, for example `nowcast-15-2026-11-12-gfs_seamless-lead1`;
the pre-registered set and its SHA live in the active
`docs/forward-lock-2026-12-06.json` (the 2026-11-10 epoch is archived in
`docs/forward-lock.json`).

## Rules

- Release only from a green `main` and a clean checkout. `make check` in a
  dirty worktree can pass using ignored or untracked source that CI never sees.
- Before tagging, verify the release commit in a fresh worktree and confirm
  package source is tracked (`git ls-files`), not merely present on disk.
- Every release has an annotated tag `vX.Y.Z` and a GitHub Release.
- Never move or reuse a release tag. Fix forward with a new PATCH release.
- Update `CHANGELOG.md` before tagging; use `Added`, `Changed`, `Fixed`,
  `Security`, and `Notes` sections for user-visible changes.
- Do not tag routine data collection, model runs, or forward-lock refreshes.
  If a release changes the forward lock, mention its SHA and the model versions
  in the release notes.
- Tags are immutable; the `Unreleased` changelog section is the only moving
  section.

## Release checklist

```bash
# 1. Verify the exact commit that will be released.
git switch main
git pull --ff-only
make check

# 2. Bump PATCH or MINOR. This updates pyproject.toml and uv.lock.
.venv/bin/uv version --bump patch   # or: --bump minor
.venv/bin/uv version                # confirm the new version

# 3. Move the changelog entries from Unreleased to the new version and date.
# 4. Review and commit the version/changelog change.
git add pyproject.toml uv.lock CHANGELOG.md
git commit -m "chore(release): vX.Y.Z"

# 5. Verify the exact commit from a clean checkout, not the dirty worktree.
git worktree add --detach /tmp/polyweather-release "$(git rev-parse HEAD)"
cd /tmp/polyweather-release
uv sync --frozen --extra dev --python 3.13
uv run pytest -q
uv run ruff check .
uv build
mkdir -p /tmp/polyweather-dist
cp dist/* /tmp/polyweather-dist/
cd -
git worktree remove /tmp/polyweather-release

# 6. Tag and push the commit and tag atomically.
git tag -a vX.Y.Z -m "PolyWeather vX.Y.Z"
git push origin main --follow-tags

# 7. Wait for the tag CI run to succeed before publishing. Local tests skip
# Postgres-backed tests unless TEST_DATABASE_URL is set; CI runs them.
TAG_RUN="$(gh run list --branch vX.Y.Z --workflow CI --limit 1 \
  --json databaseId --jq '.[0].databaseId')"
gh run watch "$TAG_RUN" --exit-status

# 8. Publish notes and artifacts only after green tag CI. The release body
# must contain the version's CHANGELOG section, not only generated commit
# notes. Replace 0.2.0 / 0.1.1 with the current and previous versions.
{
  printf '%s\n\n' 'PolyWeather `0.2.0`. Changes since `0.1.1`.'
  awk 'BEGIN{p=0} /^## \[0\.2\.0\]/{p=1;next} p && /^## \[0\.1\.1\]/{exit} p' CHANGELOG.md
  printf '\n%s\n' 'Full changelog: https://github.com/Rodvask/PolyWeather/blob/v0.2.0/CHANGELOG.md'
} > /tmp/polyweather-release-notes.md
gh release create vX.Y.Z --verify-tag --title "vX.Y.Z" \
  --notes-file /tmp/polyweather-release-notes.md /tmp/polyweather-dist/*
```

After publishing, verify that the tag points at the release commit and that the
GitHub Release is visible:

```bash
git show --stat vX.Y.Z
gh release view vX.Y.Z
```

## Hotfix

Branch from the released tag, make the smallest fix, add a PATCH changelog entry,
and release a new tag. Do not rewrite the released tag:

```bash
git switch -c hotfix/vX.Y.Z+1 vX.Y.Z
# fix + test
make check
git switch main
# merge/cherry-pick the fix, bump PATCH, and repeat the release checklist
```

## Automation

Manual releases are intentional while the project has a single maintainer and a
pre-1.0 contract. When release volume justifies it, add one of:

- **release-please** for Conventional Commits and release PRs;
- **python-semantic-release** for automatic version/tag/publish;
- a tag-triggered GitHub Actions workflow that tests, builds and attaches
  `sdist`/wheel artifacts.

Until then, Conventional Commit prefixes (`feat:`, `fix:`, `docs:`, `test:`,
`chore:`, `refactor:`) keep the history readable and make later automation
straightforward.
