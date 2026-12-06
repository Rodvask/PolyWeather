"""Storage helpers for the point-in-time research database."""

from __future__ import annotations

import json
import os
from hashlib import sha256
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from polyweather.data.forecasts import ForecastRun
    from polyweather.data.gamma import GammaEvent

# Local development database; credentials come from DATABASE_URL or PGPASSWORD.
LOCAL_DSN = "postgresql://polyweather@127.0.0.1:5433/polyweather"


def default_dsn() -> str:
    """Return ``DATABASE_URL`` or the password-less local DSN."""
    return os.getenv("DATABASE_URL", LOCAL_DSN)


# Fields that define a catalog vintage. Volatile Gamma fields (volume, liquidity,
# best bid/ask, last trade, outcome prices, spread, competitive, updatedAt) are
# deliberately excluded; they belong in book snapshots or raw payloads.
EVENT_METADATA_FIELDS = (
    "id",
    "slug",
    "title",
    "description",
    "resolutionSource",
    "active",
    "closed",
    "archived",
    "negRisk",
    "enableNegRisk",
    "negRiskAugmented",
    "negRiskMarketID",
    "enableOrderBook",
    "version",
    "startDate",
    "endDate",
    "eventDate",
    "seriesSlug",
)

MARKET_METADATA_FIELDS = (
    "id",
    "question",
    "conditionId",
    "slug",
    "groupItemTitle",
    "outcomes",
    "clobTokenIds",
    "positionIds",
    "version",
    "marketProtocol",
    "resolutionStatus",
    "orderPriceMinTickSize",
    "orderMinSize",
    "negRisk",
    "negRiskMarketID",
    "acceptingOrders",
    "active",
    "closed",
    "archived",
    "enableOrderBook",
    "endDate",
    "startDate",
    "eventStartTime",
    "resolutionSource",
    "description",
    "feesEnabled",
    "makerBaseFee",
    "takerBaseFee",
    "feeType",
    "feeSchedule",
    "groupItemThreshold",
    "marketMakerAddress",
    "umaResolutionStatus",
)


def canonical_json(payload: Any) -> str:
    """Return a deterministic JSON representation for hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def payload_hash(payload: Any) -> str:
    return sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def catalog_metadata(event: GammaEvent) -> dict[str, Any]:
    """Return the stable shape used to decide whether a catalog vintage is new."""
    markets = sorted(
        event.markets,
        key=lambda market: (market.market_id, market.slug or ""),
    )
    return {
        "event": {field: event.raw.get(field) for field in EVENT_METADATA_FIELDS},
        "markets": [
            {field: market.raw.get(field) for field in MARKET_METADATA_FIELDS} for market in markets
        ],
    }


def catalog_metadata_hash(event: GammaEvent) -> str:
    return payload_hash(catalog_metadata(event))


def forecast_content_hash(run: ForecastRun) -> str:
    """Hash forecast values without volatile fetch/generation metadata."""
    values = sorted(
        run.values,
        key=lambda value: (value.variable, value.member, value.valid_time),
    )
    return payload_hash(
        {
            "station_id": run.station_id,
            "model": run.model,
            "values": [
                (
                    value.variable,
                    value.member,
                    value.valid_time.isoformat(),
                    str(value.value),
                    value.unit,
                )
                for value in values
            ],
        }
    )
