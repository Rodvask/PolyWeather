-- Point-in-time ensemble forecast snapshots. The request timestamp is the
-- conservative model vintage because the source does not expose its cycle.
CREATE TABLE IF NOT EXISTS engine_forecasts (
    station_icao TEXT NOT NULL,
    target_date DATE NOT NULL,
    model TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    latitude DOUBLE PRECISION NOT NULL,
    longitude DOUBLE PRECISION NOT NULL,
    times JSONB NOT NULL,
    members JSONB NOT NULL,
    PRIMARY KEY (station_icao, target_date, model, fetched_at)
);
CREATE INDEX IF NOT EXISTS engine_forecasts_fetched_at_idx
    ON engine_forecasts (fetched_at);
CREATE INDEX IF NOT EXISTS engine_forecasts_lookup_idx
    ON engine_forecasts (station_icao, target_date, model, fetched_at DESC);

-- Audit which forecast snapshot (if any) contributed to a priced event.
ALTER TABLE engine_event_state
    ADD COLUMN IF NOT EXISTS forecast_members INTEGER NOT NULL DEFAULT 0;
ALTER TABLE engine_event_state
    ADD COLUMN IF NOT EXISTS forecast_at TIMESTAMPTZ;
