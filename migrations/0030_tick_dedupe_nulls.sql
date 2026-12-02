-- A plain UNIQUE constraint treats NULLs as distinct (Postgres NULLS DISTINCT),
-- so the ``ON CONFLICT DO NOTHING`` inserts in the tick store never deduped a
-- quote with a missing bid/ask or a trade without an aggressor side: replaying
-- the same WSS event appended another row. Rebuild both tick keys as NULLS NOT
-- DISTINCT so the same event stays one row. Requires Postgres 15+ (the compose
-- stack runs postgres:16).
--
-- Existing duplicates must be removed first or the new constraint cannot be
-- built. Keep the lowest id of each identical group; window PARTITION BY
-- treats NULLs as equal, which is exactly the identity the new key enforces.

DELETE FROM quote_ticks q
USING (
    SELECT quote_id,
           row_number() OVER (
               PARTITION BY token_id, observed_at, bid_price, ask_price,
                            bid_size, ask_size
               ORDER BY quote_id
           ) AS duplicate_rank
    FROM quote_ticks
) duplicates
WHERE q.quote_id = duplicates.quote_id
  AND duplicates.duplicate_rank > 1;

ALTER TABLE quote_ticks
    DROP CONSTRAINT IF EXISTS quote_ticks_token_id_observed_at_bid_price_ask_price_bid_si_key;

ALTER TABLE quote_ticks
    ADD CONSTRAINT quote_ticks_token_id_observed_at_bid_price_ask_price_bid_si_key
    UNIQUE NULLS NOT DISTINCT (
        token_id, observed_at, bid_price, ask_price, bid_size, ask_size
    );

DELETE FROM trade_ticks t
USING (
    SELECT trade_id,
           row_number() OVER (
               PARTITION BY token_id, observed_at, price, size, aggressor_side
               ORDER BY trade_id
           ) AS duplicate_rank
    FROM trade_ticks
) duplicates
WHERE t.trade_id = duplicates.trade_id
  AND duplicates.duplicate_rank > 1;

ALTER TABLE trade_ticks
    DROP CONSTRAINT IF EXISTS trade_ticks_token_id_observed_at_price_size_aggressor_side_key;

ALTER TABLE trade_ticks
    ADD CONSTRAINT trade_ticks_token_id_observed_at_price_size_aggressor_side_key
    UNIQUE NULLS NOT DISTINCT (token_id, observed_at, price, size, aggressor_side);
