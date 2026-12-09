#!/usr/bin/env python
"""Check commit subjects (or a pull request title) against the project's
Conventional Commits rules.

Examples:
    python scripts/check_commit_messages.py --range origin/main..HEAD
    python scripts/check_commit_messages.py --message "feat(engine): add cooldown"
    python scripts/check_commit_messages.py --file .git/COMMIT_EDITMSG   # commit-msg hook
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

TYPES = ("feat", "fix", "perf", "refactor", "docs", "test", "build", "ci", "chore", "revert")
MAX_SUBJECT = 72
_HEADER = re.compile(
    rf"^(?P<type>{'|'.join(TYPES)})"
    r"(?:\((?P<scope>[a-z0-9][a-z0-9._/-]*)\))?"
    r"(?P<breaking>!)?: (?P<description>\S.*)$"
)
_EXEMPT = re.compile(r"^(fixup!|squash!|amend!) ")
# GitHub appends " (#123)" to squash-merged titles; it does not count.
_PR_SUFFIX = re.compile(r" \(#\d+\)$")


def problems(subject: str) -> list[str]:
    """Return why ``subject`` breaks the rules; empty when it is valid."""
    if _EXEMPT.match(subject):
        return []
    subject = _PR_SUFFIX.sub("", subject)
    match = _HEADER.match(subject)
    if match is None:
        return [
            "expected '<type>(<scope>)!: <description>' with type in " + ", ".join(TYPES),
        ]
    found: list[str] = []
    if len(subject) > MAX_SUBJECT:
        found.append(f"subject is {len(subject)} characters; keep it within {MAX_SUBJECT}")
    description = match.group("description")
    if description.endswith("."):
        found.append("do not end the subject with a period")
    return found


def _subjects_in_range(revision_range: str) -> list[tuple[str, str]]:
    output = subprocess.run(
        ["git", "log", "--no-merges", "--format=%h%x00%s", revision_range],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [tuple(line.split("\0", 1)) for line in output.splitlines() if line]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--range", help="git revision range, e.g. origin/main..HEAD")
    group.add_argument("--message", help="a single subject or pull request title")
    group.add_argument("--file", help="commit message file (commit-msg hook)")
    args = parser.parse_args()

    if args.range:
        items = _subjects_in_range(args.range)
    elif args.file:
        with open(args.file, encoding="utf-8") as handle:
            first = next((line.rstrip("\n") for line in handle if not line.startswith("#")), "")
        items = [("message", first)]
    else:
        items = [("title", args.message)]

    failed = 0
    for ref, subject in items:
        for problem in problems(subject):
            failed += 1
            print(f"{ref}: {subject!r}: {problem}", file=sys.stderr)
    if failed:
        print("See CONTRIBUTING.md#commit-messages.", file=sys.stderr)
        return 1
    print(f"{len(items)} commit message(s) OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
