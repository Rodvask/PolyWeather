#!/usr/bin/env python
"""Print the GitHub Release body for a version from CHANGELOG.md.

The CHANGELOG section is the single source of the release notes. Exits with
an error when the version has no dated, non-empty section, so a release can
never be published without documentation.

Example:
    python scripts/release_notes.py 0.3.0 > notes.md
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/Rodvask/PolyWeather"


def changelog_section(text: str, version: str) -> str:
    """Return the body of ``## [version] - YYYY-MM-DD`` without its heading."""
    heading = re.compile(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}\s*$", re.M)
    match = heading.search(text)
    if match is None:
        raise ValueError(f"CHANGELOG.md has no dated section for {version}")
    following = re.compile(r"^## \[", re.M).search(text, match.end())
    end = following.start() if following else len(text)
    body = text[match.end() : end]
    # Drop link reference definitions that trail the last section.
    body = re.sub(r"^\[[^\]]+\]: \S+\s*$", "", body, flags=re.M).strip()
    if not body:
        raise ValueError(f"CHANGELOG.md section for {version} is empty")
    return body


_BLOCK_START = re.compile(r"^\s*(?:[-*+] |\d+[.)] |#|>|\||```|---$)")


def unwrap(markdown: str) -> str:
    """Join hard-wrapped paragraph and list-item lines into single lines.

    GitHub renders release bodies (like issues and comments) with every line
    break as a visible break, so the 80-column CHANGELOG wrapping would show
    as half-width text. Code fences, tables, headings and new list items keep
    their own lines.
    """
    out: list[str] = []
    in_fence = False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            out.append(line)
            continue
        joinable = (
            not in_fence
            and line.strip()
            and out
            and out[-1].strip()
            and not _BLOCK_START.match(line)
            and not out[-1].lstrip().startswith(("#", "|", "```"))
        )
        if joinable:
            out[-1] = f"{out[-1].rstrip()} {line.strip()}"
        else:
            out.append(line)
    return "\n".join(out)


def release_notes(text: str, version: str) -> str:
    body = unwrap(changelog_section(text, version))
    tagged = f"{REPO_URL}/blob/v{version}"
    upgrading = f"{tagged}/docs/RELEASING.md#deploying-a-release"
    return (
        f"{body}\n\n"
        "---\n\n"
        f"**Upgrading:** see [Deploying a release]({upgrading}). "
        f"**Changelog:** [CHANGELOG.md]({tagged}/CHANGELOG.md).\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="version without the leading v, e.g. 0.3.0")
    args = parser.parse_args()
    version = args.version.removeprefix("v")
    try:
        print(release_notes((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), version))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
