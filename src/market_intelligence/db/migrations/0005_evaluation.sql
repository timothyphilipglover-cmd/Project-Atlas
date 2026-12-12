-- 0005: evaluation runs, model registry, promotions, per-segment results.

CREATE TABLE evaluation_runs (
    run_id          TEXT PRIMARY KEY,
    created_at      TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('historical', 'shadow')),
    manifest_json   TEXT NOT NULL,      -- config hash, code version, data version, seed, splits
    criteria_json   TEXT NOT NULL,      -- predeclared promotion criteria (recorded BEFORE results)
    model_id        TEXT NOT NULL,
    model_version   TEXT NOT NULL,
    horizon         INTEGER NOT NULL,
    asset_class     TEXT NOT NULL,
    samples         INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed'))
);

CREATE TABLE evaluation_results (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT NOT NULL REFERENCES evaluation_runs (run_id),
    segment      TEXT NOT NULL,         -- train | validation | test
    asset_class  TEXT NOT NULL,
    horizon      INTEGER NOT NULL,
    model_id     TEXT NOT NULL,
    model_version TEXT NOT NULL,
    variant      TEXT NOT NULL,         -- e.g. raw | calibrated | baseline_persistence
    metrics_json TEXT NOT NULL,
    confusion_json TEXT NOT NULL,
    reliability_json TEXT,
    sparse       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE model_registry (
    model_id       TEXT NOT NULL,
    version        TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('baseline', 'logistic', 'binned')),
    spec_json      TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('candidate', 'active', 'retired', 'rejected')),
    gate_json      TEXT,
    created_at     TEXT NOT NULL,
    notes          TEXT,
    PRIMARY KEY (model_id, version)
);

CREATE UNIQUE INDEX one_active_per_model ON model_registry (model_id) WHERE status = 'active';

CREATE TABLE model_promotions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id       TEXT NOT NULL,
    version        TEXT NOT NULL,
    previous_model_id TEXT,
    previous_version  TEXT,
    approved_by    TEXT NOT NULL,
    approved_at    TEXT NOT NULL,
    criteria_json  TEXT NOT NULL,
    metrics_json   TEXT NOT NULL,
    evaluation_run_id TEXT REFERENCES evaluation_runs (run_id),
    revoked_at     TEXT,
    revoked_reason TEXT
);

CREATE TRIGGER promotions_append_only_delete BEFORE DELETE ON model_promotions
BEGIN SELECT RAISE(ABORT, 'promotions are history'); END;
