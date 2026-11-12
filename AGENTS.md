# Agent Instructions

## Definition of done

A task that changes files is not complete until those changes are committed on
the current branch. Do not wait for the user to ask for a commit.

Before committing:

1. Run the narrowest test that proves the change; run `make check` when the
   change is cross-cutting or release-facing.
2. Run `git diff --check`.
3. Review `git status --short` and stage only files that belong to the current
   task. Leave unrelated dirty files untouched and report them.
4. Use Conventional Commits: `feat(scope): ...`, `fix(scope): ...`,
   `docs: ...`, `chore: ...`.
5. Run `git status --short` after the commit. Files changed by the task must be
   clean; if anything remains, explain why or commit it.

Never commit `.env`, secrets, `artifacts/`, `.runtime/`, caches, or generated
data. Never amend or rewrite published commits.

## Repository invariants

- Keep paper/shadow as the default; live orders require an explicit design
  decision.
- Preserve point-in-time behavior: never backfill a feature with data observed
  after the decision timestamp.
- Missing data stays missing or explicitly stale; do not invent fallbacks.
- Read `CONTRIBUTING.md` before changing a contract, deployment workflow, or
  release process.
