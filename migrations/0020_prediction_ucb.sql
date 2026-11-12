ALTER TABLE bracket_predictions
    ADD COLUMN IF NOT EXISTS probability_ucb NUMERIC CHECK (
        probability_ucb IS NULL
        OR (probability_ucb >= 0 AND probability_ucb <= 1)
    );

COMMENT ON COLUMN bracket_predictions.probability_ucb IS
    'One-sided Wilson upper bound for the bracket probability; NO value uses 1 - ucb.';
