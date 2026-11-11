from __future__ import annotations

from scripts.audit_forward_predictions import missing_statistics


def test_primary_coverage_requires_both_statistics() -> None:
    coverage = {
        ("2026-11-10", "KLAX", "highest"),
        ("2026-11-10", "KLAX", "lowest"),
        ("2026-11-10", "KMIA", "highest"),
    }

    assert missing_statistics(coverage, "2026-11-10", "KLAX") == ()
    assert missing_statistics(coverage, "2026-11-10", "KMIA") == ("lowest",)
    assert missing_statistics(coverage, "2026-11-10", "KSEA") == (
        "highest",
        "lowest",
    )
