-- The unique token/time keys already cover token-scoped range and ordered
-- scans. The separate descending indexes had negligible usage and duplicate
-- ~9 GB across the two append-only tick tables.
DROP INDEX IF EXISTS quote_ticks_token_observed_idx;
DROP INDEX IF EXISTS wss_book_updates_token_observed_idx;
