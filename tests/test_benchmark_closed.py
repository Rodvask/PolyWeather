from __future__ import annotations

from datetime import date
from decimal import Decimal

from polyweather.domain.models import SettlementStatistic, Venue
from polyweather.domain.stations import require_station
from polyweather.models.baseline import ForecastSample
from scripts.benchmark_closed import _build_nowcast_samples


def test_nowcast_samples_use_cached_anchor_without_observation_lookup() -> None:
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    target = date(2026, 11, 10)
    key = (station.station_id, target, SettlementStatistic.HIGHEST)
    sample = ForecastSample(
        station_id=station.station_id,
        date_local=target,
        statistic=SettlementStatistic.HIGHEST,
        model="gfs_seamless",
        lead_days=1,
        forecast_f=Decimal("68"),
        observed_f=Decimal("67"),
    )
    result = _build_nowcast_samples(
        object(),  # type: ignore[arg-type]
        [sample],
        cutoff_hour=15,
        late_high_hour=15,
        stations={station.station_id: station},
        anchors={key: Decimal("75")},
    )
    assert result[key].forecast_f == Decimal("75")
    assert result[key].observed_f == Decimal("67")
