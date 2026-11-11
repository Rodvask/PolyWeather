from datetime import UTC, datetime, timedelta

import pytest

from polyweather.domain.predictions import book_quote_is_stale

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def test_book_quote_within_age_is_fresh() -> None:
    assert not book_quote_is_stale(
        observed_at=NOW - timedelta(seconds=900),
        now=NOW,
        max_age_seconds=900,
    )


def test_book_quote_older_than_age_is_stale() -> None:
    assert book_quote_is_stale(
        observed_at=NOW - timedelta(seconds=901),
        now=NOW,
        max_age_seconds=900,
    )


def test_book_quote_age_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        book_quote_is_stale(observed_at=NOW, now=NOW, max_age_seconds=0)
