from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from polyweather.data.ensemble import EnsembleForecast
from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.models import Unit
from polyweather.engine.model import (
    BlendedEstimate,
    DayTrace,
    ObservationRow,
    RiseEstimate,
    blended_bracket_probabilities,
    bracket_probabilities,
    build_traces,
    estimate_rise,
    forecast_rise_estimate,
    wilson_bounds,
)

TZ = "America/Los_Angeles"


def _row(at: datetime, raw: str, kind: str = "routine") -> ObservationRow:
    return ObservationRow(observed_at_utc=at, report_type=kind, raw=raw, temp_c=None)


def test_build_traces_uses_t_group_rounds_half_up_and_drops_speci() -> None:
    base = datetime(2026, 7, 1, 19, 53, tzinfo=UTC)  # 12:53 local
    rows = [
        # 21.4 C = 70.52 F -> 71
        _row(base, "KLAX 011953Z 25010KT 10SM CLR 21/12 A2992 RMK AO2 T02140117"),
        # SPECI at a higher temperature never counts for settlement.
        _row(base + timedelta(minutes=10), "KLAX 012003Z 26/12 RMK T02600117", kind="speci"),
        # Body-only report: 20 C = 68 F.
        _row(base + timedelta(hours=1), "KLAX 012053Z 25010KT 10SM CLR 20/12 A2992"),
    ]
    trace = build_traces(rows, TZ, Unit.F)[date(2026, 7, 1)]
    assert trace.values == (71, 68)
    assert trace.minutes == (12 * 60 + 53, 13 * 60 + 53)
    assert build_traces(rows, TZ, Unit.C)[date(2026, 7, 1)].values == (21, 20)


def test_build_traces_keeps_actual_last_obs_time_across_dst() -> None:
    # 2026-03-08 in Los Angeles jumps from 02:00 PST to 03:00 PDT.
    first = datetime(2026, 3, 8, 9, 53, tzinfo=UTC)  # 01:53 PST
    second = datetime(2026, 3, 8, 10, 53, tzinfo=UTC)  # 03:53 PDT
    rows = [
        _row(first, "KLAX 080953Z 25010KT 10SM CLR 10/02 A2992"),
        _row(second, "KLAX 081053Z 25010KT 10SM CLR 15/02 A2992"),
    ]
    trace = build_traces(rows, TZ, Unit.C)[date(2026, 3, 8)]
    assert trace.minutes == (1 * 60 + 53, 3 * 60 + 53)
    assert trace.values == (10, 15)
    # Local minute 03:53 is only 173 minutes after the local day's UTC start,
    # not 233; keep the observation timestamp instead of reconstructing it.
    assert trace.last_obs_at == second


def test_half_hourly_reports_labelled_speci_count_but_scattered_speci_do_not() -> None:
    # 10 days of :00 routine + :30 "speci" (IEM's label for half-hourly METARs)
    # and one genuine SPECI at :12 that is warmer than anything else.
    rows = []
    start = datetime(2026, 12, 1, tzinfo=UTC)
    warm = start + timedelta(days=2, hours=7, minutes=30)
    for half_hour in range(10 * 48):
        at = start + timedelta(minutes=30 * half_hour)
        kind = "routine" if at.minute == 0 else "speci"
        temp = 13 if at == warm else 12
        rows.append(_row(at, f"ZUUU {at:%d%H%M}Z CAVOK {temp:02d}/00 Q1020", kind=kind))
    speci_at = start + timedelta(days=2, hours=7, minutes=12)
    rows.append(_row(speci_at, "ZUUU 030712Z 20/00 Q1020", kind="speci"))
    day = build_traces(rows, "UTC", Unit.C)[date(2026, 12, 3)]
    assert len(day.values) == 48
    assert max(day.values) == 13  # the :30 report counts, the :12 SPECI does not


def _day(day: date, values: list[int]) -> DayTrace:
    # Hourly reports at hh:53, 24 per day, so every analog is complete.
    return DayTrace(day=day, minutes=tuple(h * 60 + 53 for h in range(24)), values=tuple(values))


def _peak_day(day: date, before: int, peak: int) -> DayTrace:
    values = [before] * 14 + [peak] * 2 + [before - 3] * 8
    return _day(day, values)


def test_estimate_rise_uses_only_complete_analog_days_before_target() -> None:
    target = date(2026, 7, 15)
    traces = {}
    for offset in range(1, 61):
        day = target - timedelta(days=offset)
        # Before 14:00 the running max is 70; the final high is 72 on even days.
        traces[day] = _peak_day(day, 70, 72 if offset % 2 == 0 else 70)
    # The target day itself and later days must not leak into the estimate.
    traces[target] = _peak_day(target, 70, 90)
    traces[target + timedelta(days=1)] = _peak_day(target, 70, 90)
    estimate = estimate_rise(
        traces,
        target=target,
        minute=14 * 60,
        max_so_far=70,
        latest=70,
        unit=Unit.F,
        window_days=60,
        min_analogs=30,
    )
    assert estimate is not None
    assert estimate.n == 60
    assert dict(estimate.counts) == {0: 30, 2: 30}


def test_estimate_rise_falls_back_from_gap_bucket_then_gives_up() -> None:
    target = date(2026, 7, 15)
    traces = {
        target - timedelta(days=offset): _peak_day(target - timedelta(days=offset), 70, 70)
        for offset in range(1, 41)
    }
    # Every analog is at its high at 14:00 (gap 0); asking about a 6 F gap
    # cannot be conditioned, so all 40 analogs are used.
    kwargs = dict(
        target=target, minute=14 * 60, max_so_far=76, latest=70, unit=Unit.F, window_days=60
    )
    estimate = estimate_rise(traces, min_analogs=40, **kwargs)
    assert estimate is not None and not estimate.conditioned_on_gap and estimate.n == 40
    assert estimate_rise(traces, min_analogs=41, **kwargs) is None


def test_bracket_probabilities_kill_brackets_below_the_running_max() -> None:
    target = date(2026, 7, 15)
    traces = {}
    for offset in range(1, 101):
        day = target - timedelta(days=offset)
        traces[day] = _peak_day(day, 70, 70 if offset <= 80 else 72)
    estimate = estimate_rise(
        traces,
        target=target,
        minute=14 * 60,
        max_so_far=70,
        latest=70,
        unit=Unit.F,
        window_days=120,
        min_analogs=50,
    )
    assert estimate is not None
    labels = ["67°F or below", "68-69°F", "70-71°F", "72-73°F", "74°F or higher"]
    brackets = [parse_bracket_label(label) for label in labels]
    probs = bracket_probabilities(estimate, 70, brackets)
    assert [round(p.p, 2) for p in probs] == [0.0, 0.0, 0.8, 0.2, 0.0]
    assert sum(p.p for p in probs) == pytest.approx(1.0)
    # Dead brackets keep a small upper bound so NO is never treated as certain.
    assert 0.0 < probs[0].p_ucb < 0.03
    assert probs[2].p_lcb < 0.8 < probs[2].p_ucb
    # 20% of analogs climbed 2 F: below the 3 F open threshold, above 2 C's.
    assert estimate.open_tail(Unit.F) == 0.0
    assert estimate.open_tail(Unit.C) == pytest.approx(0.2)


def test_wilson_bounds_are_ordered_and_clipped() -> None:
    low, high = wilson_bounds(150, 150)
    assert 0.98 < low < 1.0 and high == pytest.approx(1.0)
    assert wilson_bounds(0, 150)[0] == 0.0
    with pytest.raises(ValueError):
        wilson_bounds(0, 0)


def test_trace_requires_late_reports_to_count_as_complete() -> None:
    early = DayTrace(
        day=date(2026, 1, 1), minutes=tuple(range(0, 20 * 60, 30)), values=tuple([1] * 40)
    )
    assert not early.complete
    # Hourly stations close with 23:00 local, not 23:30: 24 reports are complete.
    hourly = DayTrace(
        day=date(2026, 1, 1), minutes=tuple(h * 60 for h in range(24)), values=tuple([1] * 24)
    )
    assert hourly.complete


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        # Half-hourly at :20/:50 (EGLC, LTFM).
        ((620, 650, 680, 710, 740, 770), 30),
        # Hourly with one missing report: the gap of 120 does not win.
        ((413, 473, 533, 653, 713, 773, 833), 60),
        # One report so far: assume the shorter schedule.
        ((413,), 30),
    ],
)
def test_cadence_follows_recent_schedule(minutes: tuple[int, ...], expected: int) -> None:
    trace = DayTrace(day=date(2026, 12, 9), minutes=minutes, values=(10,) * len(minutes))
    assert trace.cadence() == expected


def test_forecast_rise_cancels_grid_bias_and_converts_to_settlement_unit() -> None:
    target = date(2026, 12, 18)
    times = tuple(
        datetime(2026, 12, 18, hour, 0, tzinfo=UTC) for hour in range(24)
    )
    # Every member has a 15 C grid bias; only the anchored change matters.
    # Half rise 2 C after the 10:30 anchor, half rise 1 C.
    members = {}
    for index in range(20):
        rise = 2.0 if index < 10 else 1.0
        values = [15.0] * 24
        for hour in range(12, 24):
            values[hour] = 15.0 + rise
        members[f"member{index:02d}"] = tuple(values)
    forecast = EnsembleForecast(
        model="ecmwf_ifs025",
        fetched_at=datetime(2026, 12, 18, 10, 0, tzinfo=UTC),
        latitude=1.35,
        longitude=103.99,
        times=times,
        members=members,
    )
    at = datetime(2026, 12, 18, 10, 30, tzinfo=UTC)
    c_estimate = forecast_rise_estimate(
        forecast,
        target=target,
        timezone="UTC",
        at=at,
        max_so_far=70,
        latest=70,
        unit=Unit.C,
    )
    f_estimate = forecast_rise_estimate(
        forecast,
        target=target,
        timezone="UTC",
        at=at,
        max_so_far=70,
        latest=70,
        unit=Unit.F,
    )
    assert c_estimate is not None and dict(c_estimate.counts) == {2: 10, 1: 10}
    assert f_estimate is not None and dict(f_estimate.counts) == {4: 10, 2: 10}
    # A forecast peak below an earlier observed high cannot lower the day's high.
    gapped = forecast_rise_estimate(
        forecast,
        target=target,
        timezone="UTC",
        at=at,
        max_so_far=72,
        latest=70,
        unit=Unit.C,
    )
    assert gapped is not None and dict(gapped.counts) == {0: 20}
    # Nothing after the target local day or too many missing members is used.
    assert forecast_rise_estimate(
        forecast,
        target=date(2026, 12, 17),
        timezone="UTC",
        at=at,
        max_so_far=70,
        latest=70,
        unit=Unit.C,
    ) is None
    partial = EnsembleForecast(
        model=forecast.model,
        fetched_at=forecast.fetched_at,
        latitude=forecast.latitude,
        longitude=forecast.longitude,
        times=times,
        members={"member01": tuple([None, *[15.0] * 23])},
    )
    assert forecast_rise_estimate(
        partial,
        target=target,
        timezone="UTC",
        at=at,
        max_so_far=70,
        latest=70,
        unit=Unit.C,
    ) is None


def test_blended_quantile_weighs_distributions_not_sample_sizes() -> None:
    # More analog days than ensemble members must not dilute the forecast weight.
    analog = RiseEstimate(n=300, counts={0: 300}, conditioned_on_gap=True)
    forecast = RiseEstimate(n=50, counts={3: 50}, conditioned_on_gap=False)
    blended = BlendedEstimate(analog, forecast, 0.35)
    assert blended.quantile(0.65) == 0
    assert blended.quantile(0.8) == 3
    assert blended.quantile(1.0) == 3


def test_blended_estimate_and_probabilities_use_configured_weight() -> None:
    analog = RiseEstimate(n=100, counts={0: 80, 2: 20}, conditioned_on_gap=False)
    forecast = RiseEstimate(n=100, counts={0: 0, 2: 100}, conditioned_on_gap=False)
    blended = BlendedEstimate(analog, forecast, 0.25)
    assert blended.quantile(0.5) == 0
    assert blended.quantile(0.9) == 2
    assert blended.open_tail(Unit.F) == 0.0
    bracket = parse_bracket_label("72-73°F")
    assert blended.probability(70, bracket) == pytest.approx(0.4)
    probs = blended_bracket_probabilities(
        analog, forecast, 70, [bracket], forecast_weight=0.25
    )
    assert probs[0].p == pytest.approx(0.4)
    # Bounds are blended pointwise and stay ordered.
    assert probs[0].p_lcb < probs[0].p < probs[0].p_ucb
    with pytest.raises(ValueError):
        BlendedEstimate(analog, forecast, 1.5)
    with pytest.raises(ValueError):
        blended_bracket_probabilities(
            analog, forecast, 70, [bracket], forecast_weight=-0.1
        )
