from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from polyweather.domain.models import MetarObservation, ReportType
from scripts.backfill_labels import _day_is_covered, _expected_latest


def _observation(at: datetime, report_type: ReportType = ReportType.ROUTINE) -> MetarObservation:
    return MetarObservation(
        raw="KLAX 110053Z 00000KT 10SM CLR 18/12 A3000",
        station_icao="KLAX",
        report_type=report_type,
        observed_at_utc=at,
        temp_c=Decimal("18"),
        dewpoint_c=Decimal("12"),
        source="iem_asos",
    )


def test_day_is_covered_requires_both_edges() -> None:
    start = datetime(2026, 11, 10, 8, tzinfo=UTC)
    end = start + timedelta(days=1)

    complete = [_observation(start + timedelta(hours=1)), _observation(end - timedelta(hours=1))]
    assert _day_is_covered(complete, start, end)

    missing_tail = [
        _observation(start + timedelta(hours=1)),
        _observation(end - timedelta(hours=5)),
    ]
    assert not _day_is_covered(missing_tail, start, end)

    speci_only = [
        _observation(start + timedelta(hours=1)),
        _observation(end - timedelta(hours=1), ReportType.SPECI),
    ]
    assert not _day_is_covered(speci_only, start, end)


def test_day_is_covered_rejects_stale_edges() -> None:
    start = datetime(2026, 11, 10, 8, tzinfo=UTC)
    end = start + timedelta(days=1)

    complete = [_observation(start + timedelta(hours=1)), _observation(end - timedelta(hours=1))]
    assert _day_is_covered(complete, start, end)

    late_start = [
        _observation(start + timedelta(hours=2)),
        _observation(end - timedelta(hours=1)),
    ]
    assert not _day_is_covered(late_start, start, end)

    early_tail = [
        _observation(start + timedelta(hours=1)),
        _observation(end - timedelta(hours=2)),
    ]
    assert not _day_is_covered(early_tail, start, end)


def test_expected_latest_waits_for_us_local_day_tail() -> None:
    assert _expected_latest(datetime(2026, 11, 11, 2, tzinfo=UTC)) == date(2026, 11, 9)
    assert _expected_latest(datetime(2026, 11, 11, 9, tzinfo=UTC)) == date(2026, 11, 10)
