-- 0004: immutable forecasts, outcomes, invalidations, analysis runs, research candidates.

CREATE TABLE analysis_runs (
    run_id         TEXT PRIMARY KEY,
    created_at     TEXT NOT NULL,
    as_of          TEXT NOT NULL,
    kind           TEXT NOT NULL,           -- scheduled | manual | backtest | shadow
    config_hash    TEXT NOT NULL,
    code_version   TEXT NOT NULL,
    model_id       TEXT NOT NULL,
    model_version  TEXT NOT NULL,
    assets         INTEGER NOT NULL,
    forecasts      INTEGER NOT NULL DEFAULT 0,
    notes          TEXT
);

CREATE TABLE forecasts (
    forecast_id          TEXT PRIMARY KEY,
    run_id               TEXT REFERENCES analysis_runs (run_id),
    asset_id             TEXT NOT NULL REFERENCES assets (asset_id),
    asset_class          TEXT NOT NULL,
    horizon              INTEGER NOT NULL CHECK (horizon BETWEEN 1 AND 5),
    horizon_unit         TEXT NOT NULL CHECK (horizon_unit IN ('session', '24h')),
    created_at           TEXT NOT NULL,
    as_of                TEXT NOT NULL,
    reference_obs_id     INTEGER REFERENCES observations (id),
    reference_session    TEXT,
    reference_price      REAL,
    reference_source     TEXT,
    endpoint_session     TEXT,
    evaluation_deadline  TEXT,
    convention_version   TEXT NOT NULL,
    neutral_band         REAL NOT NULL,
    model_id             TEXT NOT NULL,
    model_version        TEXT NOT NULL,
    model_role           TEXT NOT NULL DEFAULT 'active' CHECK (model_role IN ('active', 'shadow')),
    feature_version      TEXT NOT NULL,
    predicted_direction  TEXT NOT NULL CHECK (predicted_direction IN ('up', 'down', 'neutral', 'abstain')),
    probability_up       REAL CHECK (probability_up IS NULL OR (probability_up >= 0 AND probability_up <= 1)),
    probability_status   TEXT NOT NULL CHECK (probability_status IN ('calibrated', 'not_calibrated', 'not_supported')),
    raw_score            REAL,
    range_low            REAL,
    range_high           REAL,
    range_method         TEXT,
    research_state       TEXT NOT NULL CHECK (research_state IN ('STRONG_BUY', 'STRONG_SELL', 'HOLD', 'NO_ACTION')),
    state_reason         TEXT NOT NULL,
    strong_sell_kind     TEXT CHECK (strong_sell_kind IS NULL OR strong_sell_kind IN ('bearish_view', 'exit_simulated_position')),
    features_json        TEXT NOT NULL,
    evidence_json        TEXT NOT NULL,
    counter_evidence_json TEXT NOT NULL,
    regime_json          TEXT NOT NULL,
    data_quality_json    TEXT NOT NULL,
    invalidation_json    TEXT NOT NULL,
    trader_inputs_json   TEXT,
    provenance_json      TEXT NOT NULL,
    is_synthetic         INTEGER NOT NULL CHECK (is_synthetic IN (0, 1)),
    supersedes_forecast_id TEXT REFERENCES forecasts (forecast_id),
    revision             INTEGER NOT NULL DEFAULT 0,
    revision_reason      TEXT,
    UNIQUE (asset_id, horizon, as_of, model_id, model_version, revision),
    CHECK (research_state <> 'STRONG_SELL' OR strong_sell_kind IS NOT NULL),
    CHECK (probability_status = 'calibrated' OR probability_up IS NULL)
);

CREATE INDEX forecasts_asset_idx ON forecasts (asset_id, as_of);
CREATE INDEX forecasts_deadline_idx ON forecasts (evaluation_deadline);

CREATE TRIGGER forecasts_no_update BEFORE UPDATE ON forecasts
BEGIN SELECT RAISE(ABORT, 'forecasts are immutable; create a linked revision'); END;
CREATE TRIGGER forecasts_no_delete BEFORE DELETE ON forecasts
BEGIN SELECT RAISE(ABORT, 'forecasts are immutable'); END;

CREATE TABLE forecast_outcomes (
    forecast_id        TEXT PRIMARY KEY REFERENCES forecasts (forecast_id),
    status             TEXT NOT NULL CHECK (status IN ('resolved', 'missing', 'invalidated', 'abstained')),
    endpoint_obs_id    INTEGER REFERENCES observations (id),
    endpoint_price     REAL,
    realized_return    REAL,
    realized_direction TEXT CHECK (realized_direction IS NULL OR realized_direction IN ('up', 'down', 'neutral')),
    is_correct         INTEGER CHECK (is_correct IS NULL OR is_correct IN (0, 1)),
    evaluated_at       TEXT NOT NULL,
    note               TEXT
);

CREATE TRIGGER outcomes_no_update BEFORE UPDATE ON forecast_outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are immutable'); END;
CREATE TRIGGER outcomes_no_delete BEFORE DELETE ON forecast_outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are immutable'); END;

CREATE TABLE forecast_invalidations (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    forecast_id    TEXT NOT NULL REFERENCES forecasts (forecast_id),
    invalidated_at TEXT NOT NULL,
    condition      TEXT NOT NULL,
    observation_id INTEGER REFERENCES observations (id),
    detail         TEXT,
    UNIQUE (forecast_id)
);

CREATE TRIGGER invalidations_no_update BEFORE UPDATE ON forecast_invalidations
BEGIN SELECT RAISE(ABORT, 'invalidations are append-only'); END;
CREATE TRIGGER invalidations_no_delete BEFORE DELETE ON forecast_invalidations
BEGIN SELECT RAISE(ABORT, 'invalidations are append-only'); END;

CREATE TABLE research_candidates (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT NOT NULL REFERENCES analysis_runs (run_id),
    asset_id   TEXT NOT NULL,
    as_of      TEXT NOT NULL,
    reasons    TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'done', 'skipped', 'dropped')),
    updated_at TEXT NOT NULL,
    UNIQUE (asset_id, as_of)
);
