from datetime import UTC, datetime, timedelta

from scripts.data_gap_report import _age_summary, _gaps, _same_timestamp_summary, _summary

TS = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def test_gaps_are_unique_and_warmup_excludes_startup() -> None:
    timestamps = [TS, TS, TS + timedelta(seconds=1), TS + timedelta(seconds=11)]

    assert _gaps(timestamps) == [1.0, 10.0]
    assert _gaps(timestamps, warmup_minutes=0.005) == [10.0]


def test_summary_counts_threshold_breaches_and_event_age_percentiles() -> None:
    summary = _summary([1.0, 10.0, 200.0])
    assert summary["p50_s"] == 10.0
    assert summary["max_s"] == 200.0
    assert summary["gt_5s"] == 2
    assert summary["gt_120s"] == 1

    age = _age_summary([0.012, 0.070, -0.001])
    assert age["n"] == 3
    assert age["p50_s"] == 0.012
    assert age["negative"] == 1


def test_same_timestamp_summary_counts_extra_rows() -> None:
    keys = [("a", TS), ("a", TS), ("a", TS + timedelta(seconds=1)), ("b", TS)]

    assert _same_timestamp_summary(keys) == {
        "same_timestamp_groups": 1,
        "same_timestamp_rows": 1,
    }
