from __future__ import annotations

from datetime import UTC, datetime, timedelta

from polyweather.data.feeds import FeedObservation, jma_blocks, parse_fmi, parse_jma, parse_nea
from polyweather.domain.stations import trading_stations
from scripts.feed_latency_report import Reading, half_move, new_highs
from scripts.probe_feeds import Probe

FMI_XML = """<?xml version="1.0" encoding="UTF-8"?>
<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0"
    xmlns:BsWfs="http://xml.fmi.fi/schema/wfs/2.0">
  <wfs:member><BsWfs:BsWfsElement>
    <BsWfs:Time>2026-12-11T21:20:00Z</BsWfs:Time>
    <BsWfs:ParameterName>t2m</BsWfs:ParameterName>
    <BsWfs:ParameterValue>-3.4</BsWfs:ParameterValue>
  </BsWfs:BsWfsElement></wfs:member>
  <wfs:member><BsWfs:BsWfsElement>
    <BsWfs:Time>2026-12-11T21:30:00Z</BsWfs:Time>
    <BsWfs:ParameterName>t2m</BsWfs:ParameterName>
    <BsWfs:ParameterValue>NaN</BsWfs:ParameterValue>
  </BsWfs:BsWfsElement></wfs:member>
</wfs:FeatureCollection>"""

EFHK = next(spec for spec in trading_stations() if spec.icao == "EFHK")
T0 = datetime(2026, 12, 11, 10, 20, tzinfo=UTC)  # 12:20 in Helsinki


def test_fmi_keeps_readings_and_skips_missing_values() -> None:
    (only,) = parse_fmi(FMI_XML, "EFHK")
    assert only.observed_at == datetime(2026, 12, 11, 21, 20, tzinfo=UTC)
    assert only.temp_c == -3.4


def test_jma_converts_jst_and_drops_flagged_readings() -> None:
    payload = {
        "20261212062000": {"temp": [12.0, 0]},
        "20261212063000": {"temp": [11.9, 1]},  # quality flag: not a normal reading
        "20261212064000": {"pressure": [1020.1, 0]},
    }
    (only,) = parse_jma(payload, "RJTT")
    assert only.observed_at == datetime(2026, 12, 11, 21, 20, tzinfo=UTC)


def test_jma_reads_the_current_and_previous_three_hour_files() -> None:
    # 06:45 JST sits in the 06 file; the 03 file may still get late rows.
    assert jma_blocks(datetime(2026, 12, 11, 21, 45, tzinfo=UTC)) == [
        "20261212_03",
        "20261212_06",
    ]
    # Just after midnight JST the previous file is yesterday's 21.
    assert jma_blocks(datetime(2026, 12, 11, 15, 5, tzinfo=UTC)) == [
        "20261211_21",
        "20261212_00",
    ]


def _metar(at: datetime, temp: float, kind: str = "METAR") -> Reading:
    return Reading("metar", at, temp, at + timedelta(minutes=4), kind)


def test_new_high_dates_the_first_feed_reading_that_showed_it() -> None:
    readings = [
        _metar(T0, 1.2),
        # Between reports the feed shows 2.4 (settles to 2) six minutes after its reading.
        Reading("fmi", T0 + timedelta(minutes=10), 2.4, T0 + timedelta(minutes=13), None),
        Reading("fmi", T0 + timedelta(minutes=20), 2.6, T0 + timedelta(minutes=23), None),
        _metar(T0 + timedelta(minutes=30), 2.3),
        # A SPECI higher still is not a settlement report.
        _metar(T0 + timedelta(minutes=40), 5.0, "SPECI"),
    ]
    (high,) = new_highs(readings, EFHK)
    assert (high.previous, high.value) == (1, 2)
    assert high.at == T0 + timedelta(minutes=30)
    assert high.feed_seen == T0 + timedelta(minutes=13)
    assert high.metar_seen == T0 + timedelta(minutes=34)


def test_half_move_finds_the_midpoint_crossing_in_either_direction() -> None:
    times = [T0 + timedelta(minutes=m) for m in (0, 2, 4, 6)]
    assert half_move(times, [0.2, 0.3, 0.6, 0.8], T0, 0.2, 0.8) == times[2]
    assert half_move(times, [0.8, 0.7, 0.4, 0.2], T0, 0.8, 0.2) == times[2]
    assert half_move(times, [0.2, 0.3, 0.4, 0.45], T0, 0.2, 0.8) is None


class _Cursor:
    def __init__(self, calls: list[tuple[str, object]]) -> None:
        self.calls = calls

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def executemany(self, sql: str, rows: object) -> None:
        self.calls.append(("many", (sql, list(rows))))

    def execute(self, sql: str, params: object) -> None:
        self.calls.append(("one", (sql, params)))


class _HealthConn:
    def __init__(self, calls: list[tuple[str, object]]) -> None:
        self.calls = calls

    def cursor(self) -> _Cursor:
        return _Cursor(self.calls)

    def commit(self) -> None:
        self.calls.append(("commit", None))


def test_probe_records_feed_heartbeats_but_not_metar_ones() -> None:
    calls: list[tuple[str, object]] = []
    probe = Probe(_HealthConn(calls), 30.0)
    seen = T0 + timedelta(seconds=30)
    probe._store(
        "fmi:EFHK",
        seen,
        [(FeedObservation("fmi", "EFHK", T0, 1.2), None)],
    )
    assert calls[-1] == ("commit", None)
    assert calls[-2][0] == "one"
    sql, params = calls[-2][1]
    assert "data_health" in sql
    assert params == ("feed_fmi", T0, 30)

    calls.clear()
    probe._store("metar", seen, [(FeedObservation("metar", "EFHK", T0, 1.2), "METAR")])
    assert [kind for kind, _ in calls] == ["many", "commit"]


def test_nea_keeps_only_the_requested_station_in_utc() -> None:
    payload = {
        "code": 0,
        "data": {
            "readings": [
                {
                    "timestamp": "2026-12-14T12:48:00+08:00",
                    "data": [
                        {"stationId": "S24", "value": 33.1},
                        {"stationId": "S109", "value": 31.0},
                    ],
                }
            ]
        },
    }
    (only,) = parse_nea(payload, "S24", "WSSS")
    assert (only.source, only.station_icao) == ("nea", "WSSS")
    assert only.observed_at == datetime(2026, 12, 14, 4, 48, tzinfo=UTC)
    assert only.temp_c == 33.1
    assert parse_nea({"data": {"readings": []}}, "S24", "WSSS") == []
