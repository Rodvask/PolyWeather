from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from polyweather.domain.models import MetarObservation, ReportType, SettlementStatistic
from polyweather.domain.stations import initial_stations
from polyweather.features.nowcast import local_cutoff_utc, observed_so_far_f


class _EmptyStore:
    def __init__(self) -> None:
        self.calls: list[tuple[str, datetime, datetime]] = []

    def metar_observations(self, station_icao: str, *, start: datetime, end: datetime, source: str):
        self.calls.append((station_icao, start, end))
        return ()


class _StaticStore:
    def __init__(self, reports: tuple[MetarObservation, ...]) -> None:
        self.reports = reports
        self.sources: list[str] = []

    def metar_observations(self, station_icao: str, *, start: datetime, end: datetime, source: str):
        self.sources.append(source)
        return self.reports


def test_local_cutoff_uses_standard_time() -> None:
    assert local_cutoff_utc(date(2026, 1, 15), 15, "America/Los_Angeles") == datetime(
        2026,
        1,
        15,
        23,
        tzinfo=UTC,
    )


def test_local_cutoff_uses_daylight_time() -> None:
    assert local_cutoff_utc(date(2026, 7, 15), 15, "America/Los_Angeles") == datetime(
        2026,
        7,
        15,
        22,
        tzinfo=UTC,
    )


def test_local_cutoff_validates_hour() -> None:
    with pytest.raises(ValueError):
        local_cutoff_utc(date(2026, 1, 15), 24, "UTC")


def test_observed_so_far_returns_none_without_reports() -> None:
    station = next(item for item in initial_stations() if item.icao == "KLAX")
    store = _EmptyStore()

    value = observed_so_far_f(
        store,  # type: ignore[arg-type]
        station,
        date(2026, 1, 15),
        SettlementStatistic.HIGHEST,
        15,
    )

    assert value is None
    assert len(store.calls) == 1
    assert store.calls[0][0] == "KLAX"
    assert store.calls[0][2] == datetime(2026, 1, 15, 23, tzinfo=UTC)
    assert store.calls[0][1] < store.calls[0][2]


def test_observed_so_far_merges_sources_and_collapses_duplicates() -> None:
    station = next(item for item in initial_stations() if item.icao == "KLAX")
    duplicate = MetarObservation(
        raw="METAR KLAX 151800Z 00000KT 10SM CLR 20/10 A3000",
        station_icao="KLAX",
        report_type=ReportType.ROUTINE,
        observed_at_utc=datetime(2026, 1, 15, 18, tzinfo=UTC),
        temp_c=Decimal("20"),
        dewpoint_c=Decimal("10"),
    )
    warmer = MetarObservation(
        raw="METAR KLAX 151900Z 00000KT 10SM CLR 25/10 A3000",
        station_icao="KLAX",
        report_type=ReportType.ROUTINE,
        observed_at_utc=datetime(2026, 1, 15, 19, tzinfo=UTC),
        temp_c=Decimal("25"),
        dewpoint_c=Decimal("10"),
    )
    store = _StaticStore((duplicate, warmer))

    value = observed_so_far_f(
        store,  # type: ignore[arg-type]
        station,
        date(2026, 1, 15),
        SettlementStatistic.HIGHEST,
        15,
        sources=("aviationweather", "iem_asos"),
    )

    assert value == Decimal("77")
    assert store.sources == ["aviationweather", "iem_asos"]


def test_observed_so_far_excludes_reports_outside_pit_window() -> None:
    station = next(item for item in initial_stations() if item.icao == "KLAX")

    def report(hour: int, temp_c: str) -> MetarObservation:
        return MetarObservation(
            raw=f"METAR KLAX 15{hour:02d}00Z 00000KT 10SM CLR {temp_c}/10 A3000",
            station_icao="KLAX",
            report_type=ReportType.ROUTINE,
            observed_at_utc=datetime(2026, 1, 15, hour, tzinfo=UTC),
            temp_c=Decimal(temp_c),
            dewpoint_c=Decimal("10"),
        )

    # The fake store deliberately returns reports outside the requested
    # window; the feature layer must still enforce the local cutoff.
    previous_day = MetarObservation(
        raw="METAR KLAX 142300Z 00000KT 10SM CLR 30/10 A3000",
        station_icao="KLAX",
        report_type=ReportType.ROUTINE,
        observed_at_utc=datetime(2026, 1, 14, 23, tzinfo=UTC),
        temp_c=Decimal("30"),
        dewpoint_c=Decimal("10"),
    )
    after_cutoff = MetarObservation(
        raw="METAR KLAX 152330Z 00000KT 10SM CLR 40/10 A3000",
        station_icao="KLAX",
        report_type=ReportType.ROUTINE,
        observed_at_utc=datetime(2026, 1, 15, 23, 30, tzinfo=UTC),
        temp_c=Decimal("40"),
        dewpoint_c=Decimal("10"),
    )
    store = _StaticStore((previous_day, report(22, "25"), report(23, "35"), after_cutoff))

    value = observed_so_far_f(
        store,  # type: ignore[arg-type]
        station,
        date(2026, 1, 15),
        SettlementStatistic.HIGHEST,
        15,
    )

    assert value == Decimal("77")
