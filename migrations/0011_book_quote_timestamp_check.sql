ALTER TABLE bracket_predictions
    ADD CONSTRAINT bracket_predictions_book_quote_timestamp_check
    CHECK (
        market_price_source IS NULL
        OR market_price_source NOT IN ('book', 'book_stale')
        OR market_price_observed_at IS NOT NULL
    ) NOT VALID;
