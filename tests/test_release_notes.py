from __future__ import annotations

import pytest

from scripts.release_notes import changelog_section, release_notes

CHANGELOG = """# Changelog

## [Unreleased]

- Pending work.

## [0.3.0] - 2026-12-09

Engine release.

### Added

- Engine.

## [0.2.0] - 2026-11-12

### Added

- Research.

[Unreleased]: https://example.com/compare/v0.3.0...HEAD
[0.3.0]: https://example.com/compare/v0.2.0...v0.3.0
"""


def test_section_stops_at_the_next_version() -> None:
    assert changelog_section(CHANGELOG, "0.3.0") == "Engine release.\n\n### Added\n\n- Engine."


def test_last_section_drops_link_references() -> None:
    assert changelog_section(CHANGELOG, "0.2.0") == "### Added\n\n- Research."


@pytest.mark.parametrize("version", ["0.4.0", "Unreleased"])
def test_missing_or_undated_section_fails(version: str) -> None:
    with pytest.raises(ValueError):
        changelog_section(CHANGELOG, version)


def test_empty_section_fails() -> None:
    with pytest.raises(ValueError, match="empty"):
        changelog_section("## [1.0.0] - 2027-01-01\n\n## [0.9.0] - 2026-12-01\n- x\n", "1.0.0")


def test_notes_link_the_tagged_docs() -> None:
    notes = release_notes(CHANGELOG, "0.3.0")
    assert notes.startswith("Engine release.")
    assert "/blob/v0.3.0/docs/RELEASING.md#deploying-a-release" in notes
