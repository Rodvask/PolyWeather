-- Append-only WSS L2 book-delta events. book_snapshots stays the REST archive.
CREATE TABLE IF NOT EXISTS wss_book_updates (
    book_update_id BIGSERIAL PRIMARY KEY,
    token_id TEXT NOT NULL,
    instrument_id TEXT NOT NULL,
    market_id TEXT,
    sequence BIGINT,
    observed_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    source TEXT NOT NULL DEFAULT 'wss',
    UNIQUE (token_id, observed_at, sequence)
);

CREATE INDEX IF NOT EXISTS wss_book_updates_token_observed_idx
    ON wss_book_updates (token_id, observed_at DESC);

CREATE INDEX IF NOT EXISTS wss_book_updates_observed_idx
    ON wss_book_updates (observed_at DESC);
