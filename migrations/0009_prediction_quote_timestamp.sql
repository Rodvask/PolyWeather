ALTER TABLE bracket_predictions
    ADD COLUMN IF NOT EXISTS market_price_observed_at TIMESTAMPTZ;
