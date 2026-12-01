-- Paper decisions can buy either side of a bracket. YES buys the bracket, NO
-- buys its complement, so settlement must know which contract was filled.
ALTER TABLE shadow_decisions
    ADD COLUMN IF NOT EXISTS side TEXT NOT NULL DEFAULT 'YES'
        CHECK (side IN ('YES', 'NO'));

COMMENT ON COLUMN shadow_decisions.side IS
    'Traded contract: YES (the bracket pays) or NO (it does not). Rows written '
    'before this migration were all YES. For a NO row, yes_token identifies the '
    'YES leg whose bid ladder priced the mirrored NO ask, best_ask and the fill '
    'columns are the NO side, and probability/probability_lcb are the NO point '
    'estimate (1 - p) and its conservative gate (1 - p_ucb).';
