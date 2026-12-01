-- Retention for the still-growing tables and the per-market catalog vintage.
--
-- Audit S3: `market_snapshots` gained one row per market for every new event
-- vintage, so it grew with markets x event changes instead of with real market
-- changes. `record_market` now compares the newest row of the same market
-- against the stable market projection hash and reuses it when nothing changed.
-- Rows written before this migration have NULL and are compared as changed
-- once; the next write fills the column and dedupes from then on.
ALTER TABLE market_snapshots
    ADD COLUMN IF NOT EXISTS metadata_hash TEXT;

COMMENT ON COLUMN market_snapshots.metadata_hash IS
    'SHA-256 of the stable Gamma market projection; NULL for legacy rows';

-- Newest row per market: the dedupe check, the retention guard and every
-- "latest market metadata" reader.
CREATE INDEX IF NOT EXISTS market_snapshots_market_snapshot_idx
    ON market_snapshots (market_id, snapshot_id DESC);

-- Retention must never delete a catalog row or a book that a prediction or a
-- paper/shadow decision references. These are the guard lookups.
CREATE INDEX IF NOT EXISTS bracket_predictions_market_idx
    ON bracket_predictions (market_id);
CREATE INDEX IF NOT EXISTS bracket_predictions_token_book_idx
    ON bracket_predictions (yes_token, market_price_observed_at);
CREATE INDEX IF NOT EXISTS shadow_decisions_market_idx
    ON shadow_decisions (market_id);
CREATE INDEX IF NOT EXISTS shadow_decisions_token_book_idx
    ON shadow_decisions (yes_token, book_observed_at);

-- Retention filters by age only. BRIN mirrors migration 0028 for `quote_ticks`:
-- tiny for time-ordered inserts and it lets a pruner skip old blocks.
CREATE INDEX IF NOT EXISTS trade_ticks_received_brin
    ON trade_ticks USING brin (received_at);
CREATE INDEX IF NOT EXISTS book_snapshots_observed_brin
    ON book_snapshots USING brin (observed_at);
CREATE INDEX IF NOT EXISTS data_api_trades_observed_brin
    ON data_api_trades USING brin (observed_at);
CREATE INDEX IF NOT EXISTS data_api_activity_observed_brin
    ON data_api_activity USING brin (observed_at);
