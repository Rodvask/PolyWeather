from datetime import date

from polyweather.data.gamma import parse_gamma_event
from scripts.data_quality_report import (
    _ends_in_local_day,
    _event_local_date,
    _is_dst_day,
    classify_catalog_errors,
    price_coverage,
)


def test_classify_catalog_errors_groups_stable_categories() -> None:
    errors = (
        "market: unit F != station C",
        "market: unsupported bracket label: '50–51 °F'",
        "expected 1 lower tail, got 0",
        "market: gap/overlap",
        "empty ladder",
    )
    assert classify_catalog_errors(errors) == {
        "unit_mismatch",
        "unsupported_label",
        "ladder_shape",
        "empty_ladder",
    }


def test_price_coverage_counts_missing_tokens_and_fidelity() -> None:
    summary = price_coverage(
        [("a", 15, 10), ("a", 15, 5), ("b", 60, 2)],
        token_count=3,
    )
    assert summary == {
        "tokens": 3,
        "tokens_with_prices": 2,
        "tokens_missing": 1,
        "tokens_without_15m": 1,
        "points": 17,
        "fidelity": {15: 15, 60: 2},
    }


def test_timezone_audit_detects_end_date_on_previous_local_day() -> None:
    event = parse_gamma_event(
        {
            "id": "e1",
            "slug": "highest-temperature-in-chicago-on-december-4",
            "title": "Highest temperature in Chicago on December 4?",
            "endDate": "2025-12-04T00:00:00Z",
            "markets": [],
        }
    )
    assert _event_local_date(event, "America/Chicago") == date(2025, 12, 3)
    assert _ends_in_local_day(event, date(2025, 12, 4), "America/Chicago") is False


def test_dst_day_detection_for_us_transitions() -> None:
    assert _is_dst_day(date(2025, 3, 9), "America/New_York")
    assert _is_dst_day(date(2025, 11, 2), "America/New_York")
    assert not _is_dst_day(date(2025, 3, 10), "America/New_York")


def test_dst_day_detection_for_london_transitions() -> None:
    assert _is_dst_day(date(2025, 3, 30), "Europe/London")
    assert _is_dst_day(date(2025, 10, 26), "Europe/London")
    assert not _is_dst_day(date(2025, 3, 31), "Europe/London")
