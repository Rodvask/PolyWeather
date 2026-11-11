CREATE TABLE IF NOT EXISTS event_snapshots (
    snapshot_id BIGSERIAL PRIMARY KEY,
    event_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    title TEXT,
    active BOOLEAN NOT NULL,
    closed BOOLEAN NOT NULL,
    neg_risk BOOLEAN NOT NULL,
    raw JSONB NOT NULL,
    raw_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (event_id, raw_hash)
);

CREATE INDEX IF NOT EXISTS event_snapshots_slug_observed_idx
    ON event_snapshots (slug, observed_at DESC);

CREATE TABLE IF NOT EXISTS market_snapshots (
    snapshot_id BIGSERIAL PRIMARY KEY,
    event_snapshot_id BIGINT NOT NULL REFERENCES event_snapshots (snapshot_id) ON DELETE CASCADE,
    market_id TEXT NOT NULL,
    event_slug TEXT,
    slug TEXT,
    condition_id TEXT,
    question TEXT NOT NULL,
    label TEXT,
    version TEXT,
    market_protocol TEXT,
    token_yes TEXT,
    token_no TEXT,
    tick_size NUMERIC,
    min_order_size NUMERIC,
    neg_risk BOOLEAN NOT NULL,
    accepting_orders BOOLEAN NOT NULL,
    closed BOOLEAN NOT NULL,
    end_date TIMESTAMPTZ,
    resolution_source TEXT,
    raw JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (event_snapshot_id, market_id)
);

CREATE INDEX IF NOT EXISTS market_snapshots_market_idx
    ON market_snapshots (market_id);

CREATE TABLE IF NOT EXISTS book_snapshots (
    book_id BIGSERIAL PRIMARY KEY,
    market_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    best_bid NUMERIC,
    best_ask NUMERIC,
    bid_size NUMERIC,
    ask_size NUMERIC,
    bids JSONB NOT NULL,
    asks JSONB NOT NULL,
    raw_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (market_id, token_id, observed_at)
);

CREATE INDEX IF NOT EXISTS book_snapshots_token_observed_idx
    ON book_snapshots (token_id, observed_at DESC);

CREATE TABLE IF NOT EXISTS metar_reports (
    station_icao TEXT NOT NULL,
    observed_at_utc TIMESTAMPTZ NOT NULL,
    report_type TEXT NOT NULL,
    raw TEXT NOT NULL,
    temp_c NUMERIC,
    dewpoint_c NUMERIC,
    is_correction BOOLEAN NOT NULL,
    source TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    raw_hash TEXT NOT NULL,
    PRIMARY KEY (station_icao, observed_at_utc, raw_hash)
);

CREATE TABLE IF NOT EXISTS data_health (
    source TEXT PRIMARY KEY,
    last_ts TIMESTAMPTZ,
    lag_s BIGINT,
    status TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
