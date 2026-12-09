-- Retire the research system. The observation-driven engine reads only
-- metar_reports, the WSS tick/book tables and its own engine_* tables; the
-- prediction, model registry, drift, forecast, label, shadow, Data API and REST
-- book/price tables have no writer or reader left. Dependents are dropped
-- before the tables they reference; their indexes go with the tables.

DROP TABLE IF EXISTS shadow_decisions;
DROP TABLE IF EXISTS bracket_predictions;
DROP TABLE IF EXISTS prediction_runs;
DROP TABLE IF EXISTS model_promotions;
DROP TABLE IF EXISTS model_evaluations;
DROP TABLE IF EXISTS model_versions;
DROP TABLE IF EXISTS drift_scopes;
DROP TABLE IF EXISTS drift_reports;
DROP TABLE IF EXISTS forecast_values;
DROP TABLE IF EXISTS forecast_runs;
DROP TABLE IF EXISTS previous_daily_forecasts;
DROP TABLE IF EXISTS settlement_labels;
DROP TABLE IF EXISTS data_api_trades;
DROP TABLE IF EXISTS data_api_activity;
DROP TABLE IF EXISTS book_snapshots;
DROP TABLE IF EXISTS price_history;

-- Health sources of retired jobs.
DELETE FROM data_health
WHERE source IN (
    'clob', 'gamma', 'metar', 'forecasts', 'prices', 'nws_cli', 'labels_iem',
    'shadow_scheduler', 'nowcast_scheduler', 'forward_audit', 'forward_score',
    'challenger_weekly', 'drift_snapshot', 'prune_book_snapshots',
    'prune_market_snapshots', 'prune_event_snapshots'
);
