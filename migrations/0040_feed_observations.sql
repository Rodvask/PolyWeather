-- Readings of high-frequency station feeds and of the METAR for the same
-- stations, with the time each first appeared (scripts/probe_feeds.py). Used to
-- measure whether a feed reports before the METAR and before the market moves.
-- first_seen_at is NULL when the arrival time is unknown: readings already
-- published when the probe (re)started or after a gap in its polling.
CREATE TABLE IF NOT EXISTS feed_observations (
    source        TEXT NOT NULL,
    station_icao  TEXT NOT NULL,
    observed_at   TIMESTAMPTZ NOT NULL,
    temp_c        DOUBLE PRECISION NOT NULL,
    first_seen_at TIMESTAMPTZ,
    report_type   TEXT,
    PRIMARY KEY (source, station_icao, observed_at)
);
