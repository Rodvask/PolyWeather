from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from polyweather.domain.labels import label_from_reports
from polyweather.domain.models import MetarObservation, ReportType, SettlementStatistic, Venue
from polyweather.domain.stations import require_station
from polyweather.storage.postgres import PostgresStore

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def _observation(temp: Decimal, report_type: ReportType = ReportType.ROUTINE) -> MetarObservation:
    return MetarObservation(
        raw=f"KLAX 080053Z 25012KT 10SM CLR 20/10 A2999 RMK T{temp}",
        station_icao="KLAX",
        report_type=report_type,
        observed_at_utc=datetime(2026, 11, 8, 0, 53, tzinfo=UTC),
        temp_c=temp,
        dewpoint_c=None,
    )


def test_label_excludes_speci_and_uses_routine_extreme() -> None:
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    observations = (
        _observation(Decimal("20")),
        _observation(Decimal("30"), ReportType.SPECI),
        _observation(Decimal("18")),
    )
    highest = label_from_reports(
        station,
        date(2099, 1, 1),
        SettlementStatistic.HIGHEST,
        observations,
    )
    lowest = label_from_reports(
        station,
        date(2099, 1, 1),
        SettlementStatistic.LOWEST,
        observations,
    )
    assert highest.value == Decimal("68")
    assert highest.report_count == 3
    assert highest.routine_report_count == 2
    assert highest.unit.value == "F"
    assert lowest.value == Decimal("64")


def test_label_without_routine_temperature_fails() -> None:
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    with pytest.raises(ValueError):
        label_from_reports(
            station,
            date(2099, 1, 1),
            SettlementStatistic.HIGHEST,
            (_observation(Decimal("20"), ReportType.SPECI),),
        )


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_label_persistence_is_idempotent() -> None:
    assert TEST_DSN is not None
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    label = label_from_reports(
        station,
        date(2099, 1, 1),
        SettlementStatistic.HIGHEST,
        (_observation(Decimal("20")),),
    )
    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_label(label) is True
            assert store.record_label(label) is False
            corrected = replace(label, value=Decimal("21"))
            assert store.record_label(corrected) is True
            assert store.record_label(corrected) is False
            revisions = store.conn.execute(
                """
                SELECT revision, value FROM settlement_labels
                WHERE station_id = %s AND date_local = %s
                  AND statistic = %s AND source = %s AND input_source = %s
                  AND parser_version = %s
                ORDER BY revision
                """,
                (
                    label.station_id,
                    label.date_local,
                    label.statistic.value,
                    label.source.value,
                    label.input_source,
                    label.parser_version,
                ),
            ).fetchall()
            assert revisions == [(1, label.value), (2, Decimal("21"))]
            assert store.counts()["settlement_labels"] >= 1
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_training_samples_uses_latest_label_revision_once() -> None:
    assert TEST_DSN is not None
    from uuid import uuid4

    station = f"TEST:REV:{uuid4().hex[:8]}"
    target = date(2031, 3, 1)
    model = "revision_test"
    with PostgresStore(TEST_DSN) as store:
        try:
            store.conn.execute(
                """
                INSERT INTO previous_daily_forecasts (
                    station_id, model, lead_days, date_local, statistic, value,
                    unit, hour_count, source, fetched_at
                ) VALUES (%s, %s, 1, %s, 'highest', 20, 'C', 24,
                          'open_meteo_previous_runs', now())
                """,
                (station, model, target),
            )
            for revision, value in ((1, 68), (2, 69)):
                store.conn.execute(
                    """
                    INSERT INTO settlement_labels (
                        station_id, date_local, statistic, source, input_source,
                        value, unit, bracket, report_count, routine_report_count,
                        parser_version, revision
                    ) VALUES (%s, %s, 'highest', 'metar_routine', 'test', %s, 'F',
                              '', 1, 1, 'revision-v1', %s)
                    """,
                    (station, target, value, revision),
                )
            store.commit()
            samples = store.training_samples(
                model=model,
                lead_days=1,
                start=target,
                end=target,
                source="metar_routine",
                input_source="test",
            )
            assert len(samples) == 1
            assert samples[0].observed_f == Decimal("69")
        finally:
            store.conn.rollback()
            store.conn.execute(
                "DELETE FROM settlement_labels WHERE station_id = %s",
                (station,),
            )
            store.conn.execute(
                "DELETE FROM previous_daily_forecasts WHERE station_id = %s",
                (station,),
            )
            store.commit()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_latest_label_selects_latest_revision() -> None:
    assert TEST_DSN is not None
    from uuid import uuid4

    station = f"TEST:LATEST:{uuid4().hex[:8]}"
    target = date(2031, 4, 1)
    with PostgresStore(TEST_DSN) as store:
        try:
            for revision, value in ((1, 68), (2, 70)):
                store.conn.execute(
                    """
                    INSERT INTO settlement_labels (
                        station_id, date_local, statistic, source, input_source,
                        value, unit, bracket, report_count, routine_report_count,
                        parser_version, revision
                    ) VALUES (%s, %s, 'highest', 'metar_routine', 'test', %s, 'F',
                              '', 1, 1, 'latest-v1', %s)
                    """,
                    (station, target, value, revision),
                )
            store.commit()
            label = store.latest_label(
                station_id=station,
                date_local=target,
                statistic=SettlementStatistic.HIGHEST,
                source="metar_routine",
            )
            assert label is not None
            assert label[0] == Decimal("70")
        finally:
            store.conn.rollback()
            store.conn.execute(
                "DELETE FROM settlement_labels WHERE station_id = %s",
                (station,),
            )
            store.commit()


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_training_samples_honours_label_as_of() -> None:
    assert TEST_DSN is not None
    from uuid import uuid4

    station = f"TEST:ASOF:{uuid4().hex[:8]}"
    target = date(2031, 5, 1)
    model = "asof_test"
    with PostgresStore(TEST_DSN) as store:
        try:
            store.conn.execute(
                """
                INSERT INTO previous_daily_forecasts (
                    station_id, model, lead_days, date_local, statistic, value,
                    unit, hour_count, source, fetched_at
                ) VALUES (%s, %s, 1, %s, 'highest', 20, 'C', 24,
                          'open_meteo_previous_runs', now())
                """,
                (station, model, target),
            )
            for revision, value, computed in (
                (1, 68, datetime(2031, 5, 2, 10, tzinfo=UTC)),
                (2, 70, datetime(2031, 5, 3, 10, tzinfo=UTC)),
            ):
                store.conn.execute(
                    """
                    INSERT INTO settlement_labels (
                        station_id, date_local, statistic, source, input_source,
                        value, unit, bracket, report_count, routine_report_count,
                        parser_version, revision, computed_at
                    ) VALUES (%s, %s, 'highest', 'metar_routine', 'test', %s, 'F',
                              '', 1, 1, 'asof-v1', %s, %s)
                    """,
                    (station, target, value, revision, computed),
                )
            store.commit()
            early = store.training_samples(
                model=model,
                lead_days=1,
                start=target,
                end=target,
                source="metar_routine",
                input_source="test",
                label_as_of=datetime(2031, 5, 2, 12, tzinfo=UTC),
            )
            late = store.training_samples(
                model=model,
                lead_days=1,
                start=target,
                end=target,
                source="metar_routine",
                input_source="test",
                label_as_of=datetime(2031, 5, 4, 12, tzinfo=UTC),
            )
            assert [sample.observed_f for sample in early] == [Decimal("68")]
            assert [sample.observed_f for sample in late] == [Decimal("70")]
        finally:
            store.conn.rollback()
            store.conn.execute(
                "DELETE FROM settlement_labels WHERE station_id = %s",
                (station,),
            )
            store.conn.execute(
                "DELETE FROM previous_daily_forecasts WHERE station_id = %s",
                (station,),
            )
            store.conn.commit()
