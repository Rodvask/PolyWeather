#!/usr/bin/env python
"""Cut the next release section of CHANGELOG.md from ``## [Unreleased]``.

Picks the version (``--bump auto`` reads the Unreleased sections: anything but
Fixed, Security or Notes is a MINOR change), moves the Unreleased entries under
``## [X.Y.Z] - YYYY-MM-DD`` with the summary sentence, leaves an empty
Unreleased section, updates the compare links, and prints the new version.
The pyproject version is bumped separately (``uv version X.Y.Z``).

Example:
    python scripts/prepare_release.py --current 0.4.0 --summary "..." --date 2026-12-10
"""

from __future__ import annotations

import argparse
import re
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/Rodvask/PolyWeather"
BUMPS = ("auto", "patch", "minor", "major")
# Unreleased sections that only fix things; any other section is a feature,
# behavior or configuration change and needs a MINOR version (see RELEASING.md).
PATCH_SECTIONS = frozenset({"Fixed", "Security", "Notes"})

_UNRELEASED = re.compile(r"^## \[Unreleased\][ \t]*\n", re.M)
_NEXT_VERSION = re.compile(r"^## \[", re.M)
_SECTION = re.compile(r"^### (.+?)\s*$", re.M)
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def unreleased(text: str) -> tuple[int, int, str]:
    """Return ``(start, end, body)`` of the Unreleased section body."""
    match = _UNRELEASED.search(text)
    if match is None:
        raise ValueError("CHANGELOG.md has no '## [Unreleased]' section")
    following = _NEXT_VERSION.search(text, match.end())
    end = following.start() if following else len(text)
    return match.end(), end, text[match.end() : end].strip()


def sections(body: str) -> set[str]:
    """Names of the ``###`` sections that have at least one entry."""
    found: set[str] = set()
    matches = list(_SECTION.finditer(body))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        if body[match.end() : end].strip():
            found.add(match.group(1))
    return found


def next_version(current: str, body: str, bump: str = "auto") -> str:
    match = _VERSION.match(current)
    if match is None:
        raise ValueError(f"current version {current!r} is not X.Y.Z")
    if bump not in BUMPS:
        raise ValueError(f"bump must be one of {', '.join(BUMPS)}")
    if not body:
        raise ValueError("the Unreleased section is empty: nothing to release")
    if bump == "auto":
        bump = "patch" if sections(body) <= PATCH_SECTIONS else "minor"
    major, minor, patch = (int(part) for part in match.groups())
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def cut(text: str, *, current: str, version: str, date: str, summary: str) -> str:
    """Return the CHANGELOG with the Unreleased entries released as ``version``."""
    if re.search(rf"^## \[{re.escape(version)}\]", text, re.M):
        raise ValueError(f"CHANGELOG.md already has a section for {version}")
    summary = " ".join(summary.split())
    if not summary:
        raise ValueError("a one- or two-sentence summary is required")
    start, end, body = unreleased(text)
    released = (
        f"\n## [{version}] - {date}\n\n"
        f"{textwrap.fill(summary, width=79)}\n\n"
        f"{body}\n\n"
    )
    text = text[:start] + released + text[end:]
    unreleased_link = f"[Unreleased]: {REPO_URL}/compare/v{current}...HEAD"
    if unreleased_link not in text:
        raise ValueError(f"CHANGELOG.md has no link line {unreleased_link!r}")
    return text.replace(
        unreleased_link,
        f"[Unreleased]: {REPO_URL}/compare/v{version}...HEAD\n"
        f"[{version}]: {REPO_URL}/compare/v{current}...v{version}",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current", required=True, help="released version, e.g. 0.4.0")
    parser.add_argument("--summary", required=True, help="one or two sentences")
    parser.add_argument("--date", required=True, help="release date, YYYY-MM-DD (UTC)")
    parser.add_argument("--bump", choices=BUMPS, default="auto")
    args = parser.parse_args()
    path = ROOT / "CHANGELOG.md"
    try:
        text = path.read_text(encoding="utf-8")
        version = next_version(args.current, unreleased(text)[2], args.bump)
        path.write_text(
            cut(text, current=args.current, version=version, date=args.date,
                summary=args.summary),
            encoding="utf-8",
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
