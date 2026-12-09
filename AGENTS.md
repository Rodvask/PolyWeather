# Agent Instructions

## Definition of done

A task that changes files is not complete until those changes are committed,
pushed, and green in CI. Do not wait for the user to ask.

1. Run the narrowest test that proves the change; run `make check` when the
   change is cross-cutting or release-facing.
2. Run `git diff --check`.
3. Review `git status --short` and stage only files that belong to the current
   task. Leave unrelated dirty files untouched and report them.
4. Add a line under `## [Unreleased]` in `CHANGELOG.md` for any user-visible
   change (behavior, configuration, deployment, dashboard). Internal refactors
   and test-only changes do not need one.
5. Commit following `CONTRIBUTING.md#commit-messages` (Conventional Commits,
   imperative summary within 72 characters, no trailing period, `!` for breaking
   changes). CI rejects other subjects.
6. Push the branch (`git push origin <branch>`) and confirm the CI run for the
   pushed commit succeeds (`gh run list --limit 1`). A red run is not done.
7. Run `git status --short` after the push. Files changed by the task must be
   clean; if anything remains, explain why.

Releases (version bump, tag, GitHub Release) follow `docs/RELEASING.md` and
happen only when the user asks for one.

Never commit `.env`, secrets, `.runtime/`, caches, generated data, or
host-specific deployment files (`docker/sites/*.caddy`,
`docker/compose.local.yaml`). Never amend, force-push, or rewrite published
commits or tags.

## Repository invariants

- Everything in the repository is in English: code, comments, UI copy, docs,
  commit messages. The project is open source.
- Paper is the default mode. Live orders require `ENGINE_MODE=live` plus the
  explicit confirmation; do not weaken that gate.
- Preserve point-in-time behavior: never use data observed after the decision
  timestamp.
- Missing data stays missing or explicitly stale; do not invent fallbacks.
- The repository describes a generic deployment. Domains, other projects'
  proxy routes and host networks belong in untracked local files.
- Read `CONTRIBUTING.md` before changing a contract, deployment workflow, or
  release process.
