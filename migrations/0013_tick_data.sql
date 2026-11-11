-- Forward-only top-of-book and trade ticks from the CLOB market WebSocket.
-- The REST /book collector remains the full-depth point-in-time snapshot.

CREATE TABLE IF NOT EXISTS quote_ticks (
    quote_id BIGSERIAL PRIMARY KEY,
    token_id TEXT NOT NULL,
    instrument_id TEXT NOT NULL,
    market_id TEXT,
    bid_price NUMERIC,
    ask_price NUMERIC,
    bid_size NUMERIC,
    ask_size NUMERIC,
    observed_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    source TEXT NOT NULL DEFAULT 'wss',
    UNIQUE (token_id, observed_at, bid_price, ask_price, bid_size, ask_size)
);

CREATE INDEX IF NOT EXISTS quote_ticks_token_observed_idx
    ON quote_ticks (token_id, observed_at DESC);

CREATE TABLE IF NOT EXISTS trade_ticks (
    trade_id BIGSERIAL PRIMARY KEY,
    token_id TEXT NOT NULL,
    instrument_id TEXT NOT NULL,
    market_id TEXT,
    price NUMERIC NOT NULL,
    size NUMERIC NOT NULL,
    aggressor_side TEXT,
    exchange_trade_id TEXT,
    observed_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    source TEXT NOT NULL DEFAULT 'wss',
    UNIQUE (token_id, observed_at, price, size, aggressor_side)
);

CREATE INDEX IF NOT EXISTS trade_ticks_token_observed_idx
    ON trade_ticks (token_id, observed_at DESC);
