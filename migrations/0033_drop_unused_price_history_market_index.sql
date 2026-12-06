-- price_history is only read by token_id (the primary key covers token/time
-- scans). The market_id index recorded zero scans since the 2026-12-01 restore
-- and only adds write and storage cost (~82 MB).
DROP INDEX IF EXISTS price_history_market_observed_idx;
