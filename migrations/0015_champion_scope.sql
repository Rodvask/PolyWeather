CREATE UNIQUE INDEX IF NOT EXISTS model_versions_champion_scope_idx
    ON model_versions (
        model_family,
        COALESCE(NULLIF(config->>'lead_days', '')::int, 0)
    )
    WHERE status = 'champion';
