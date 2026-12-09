from __future__ import annotations

import pytest

from scripts.prepare_release import cut, next_version, unreleased
from scripts.release_notes import changelog_section

REPO = "https://github.com/Rodvask/PolyWeather"
CHANGELOG = f"""# Changelog

## [Unreleased]

### Added

- Release pull requests.

### Fixed

- A bug.

## [0.4.0] - 2026-12-09

Previous release.

### Fixed

- Old bug.

[Unreleased]: {REPO}/compare/v0.4.0...HEAD
[0.4.0]: {REPO}/compare/v0.3.0...v0.4.0
"""


@pytest.mark.parametrize(
    ("body", "bump", "expected"),
    [
        # Any feature, behavior or configuration section is MINOR.
        ("### Added\n\n- x\n\n### Fixed\n\n- y", "auto", "0.5.0"),
        ("### Upgrade notes\n\n- run x\n\n### Fixed\n\n- y", "auto", "0.5.0"),
        # Only fixes (and notes) are PATCH; empty headings do not count.
        ("### Added\n\n### Fixed\n\n- y\n\n### Notes\n\n- z", "auto", "0.4.1"),
        # An explicit bump wins.
        ("### Fixed\n\n- y", "minor", "0.5.0"),
        ("### Fixed\n\n- y", "major", "1.0.0"),
    ],
)
def test_next_version(body: str, bump: str, expected: str) -> None:
    assert next_version("0.4.0", body, bump) == expected


def test_empty_unreleased_cannot_be_released() -> None:
    with pytest.raises(ValueError, match="empty"):
        next_version("0.4.0", "", "auto")


def test_cut_moves_entries_and_links() -> None:
    body = unreleased(CHANGELOG)[2]
    version = next_version("0.4.0", body)
    text = cut(
        CHANGELOG,
        current="0.4.0",
        version=version,
        date="2026-12-10",
        summary="Release pull requests  and a fix.",
    )
    assert unreleased(text)[2] == ""
    assert changelog_section(text, "0.5.0") == (
        "Release pull requests and a fix.\n\n" + body
    )
    assert changelog_section(text, "0.4.0").startswith("Previous release.")
    assert f"[Unreleased]: {REPO}/compare/v0.5.0...HEAD\n" in text
    assert f"[0.5.0]: {REPO}/compare/v0.4.0...v0.5.0\n" in text


@pytest.mark.parametrize(
    ("version", "summary", "match"),
    [
        ("0.4.0", "Again.", "already has a section"),
        ("0.5.0", "   ", "summary"),
    ],
)
def test_cut_rejects_duplicates_and_missing_summary(version: str, summary: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        cut(CHANGELOG, current="0.4.0", version=version, date="2026-12-10", summary=summary)
