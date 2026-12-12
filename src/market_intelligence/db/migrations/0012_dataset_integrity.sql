-- 0012: dataset integrity (dataset-manifest milestone).
-- * observation_corrections: a later delivery that disagrees with a stored bar is kept as an
--   explicit correction record beside the original. The original is never overwritten.
-- * action_imports / corporate_actions: user-supplied corporate actions with provenance and
--   a declared coverage window (the user's statement that the file lists every action for
--   the asset in that period). Nothing is inferred. Records are append-only; a corrected
--   record supersedes, never replaces, an earlier one.
-- * forecast_outcomes gains a 'void' status: a corporate action without a known price
--   factor inside the forecast window makes the outcome unmeasurable. SQLite cannot alter a
--   CHECK constraint, so the table is rebuilt with identical columns and rows and its
--   immutability triggers are recreated (same pattern as 0010).

ALTER TABLE ingest_runs ADD COLUMN rows_corrected INTEGER NOT NULL DEFAULT 0;

CREATE TABLE observation_corrections (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id INTEGER NOT NULL REFERENCES observations (id),
    asset_id       TEXT NOT NULL,
    provider       TEXT NOT NULL,
    session_date   TEXT NOT NULL,
    open           REAL NOT NULL,
    high           REAL NOT NULL,
    low            REAL NOT NULL,
    close          REAL NOT NULL,
    volume         REAL NOT NULL,
    adjustment     TEXT NOT NULL,
    raw_hash       TEXT NOT NULL,
    ingest_run_id  INTEGER REFERENCES ingest_runs (id),
    recorded_at    TEXT NOT NULL,
    UNIQUE (observation_id, raw_hash)
);
CREATE INDEX observation_corrections_series_idx
    ON observation_corrections (asset_id, provider, session_date);
CREATE TRIGGER observation_corrections_no_update BEFORE UPDATE ON observation_corrections
BEGIN SELECT RAISE(ABORT, 'correction records are append-only'); END;
CREATE TRIGGER observation_corrections_no_delete BEFORE DELETE ON observation_corrections
BEGIN SELECT RAISE(ABORT, 'correction records are append-only'); END;

CREATE TABLE action_imports (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id          TEXT NOT NULL REFERENCES assets (asset_id),
    source            TEXT NOT NULL,
    file              TEXT NOT NULL,
    sha256            TEXT NOT NULL,
    bytes             INTEGER NOT NULL,
    covers_from       TEXT NOT NULL,
    covers_to         TEXT NOT NULL,
    rows              INTEGER NOT NULL,
    inserted          INTEGER NOT NULL,
    duplicate         INTEGER NOT NULL,
    corrected         INTEGER NOT NULL,
    permitted_by_user INTEGER NOT NULL CHECK (permitted_by_user = 1),
    imported_at       TEXT NOT NULL,
    CHECK (covers_from <= covers_to)
);
CREATE TRIGGER action_imports_no_update BEFORE UPDATE ON action_imports
BEGIN SELECT RAISE(ABORT, 'corporate-action imports are append-only'); END;
CREATE TRIGGER action_imports_no_delete BEFORE DELETE ON action_imports
BEGIN SELECT RAISE(ABORT, 'corporate-action imports are append-only'); END;

CREATE TABLE corporate_actions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id     TEXT NOT NULL REFERENCES assets (asset_id),
    action_type  TEXT NOT NULL CHECK (action_type IN
                 ('split', 'stock_dividend', 'cash_dividend', 'spin_off', 'symbol_change', 'other')),
    ex_date      TEXT NOT NULL,
    ratio        REAL CHECK (ratio IS NULL OR ratio > 0),
    amount       REAL CHECK (amount IS NULL OR amount > 0),
    currency     TEXT,
    price_factor REAL CHECK (price_factor IS NULL OR price_factor > 0),
    description  TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL,
    import_id    INTEGER NOT NULL REFERENCES action_imports (id),
    supersedes   INTEGER REFERENCES corporate_actions (id),
    raw_hash     TEXT NOT NULL,
    recorded_at  TEXT NOT NULL,
    CHECK (action_type NOT IN ('split', 'stock_dividend') OR (ratio IS NOT NULL AND price_factor IS NOT NULL)),
    CHECK (action_type <> 'cash_dividend' OR (amount IS NOT NULL AND currency IS NOT NULL AND price_factor IS NULL)),
    CHECK (action_type <> 'symbol_change' OR price_factor IS NULL)
);
CREATE INDEX corporate_actions_asset_idx ON corporate_actions (asset_id, ex_date);
CREATE TRIGGER corporate_actions_no_update BEFORE UPDATE ON corporate_actions
BEGIN SELECT RAISE(ABORT, 'corporate actions are append-only'); END;
CREATE TRIGGER corporate_actions_no_delete BEFORE DELETE ON corporate_actions
BEGIN SELECT RAISE(ABORT, 'corporate actions are append-only'); END;

CREATE TABLE forecast_outcomes_v3 (
    forecast_id        TEXT PRIMARY KEY REFERENCES forecasts (forecast_id),
    status             TEXT NOT NULL CHECK (status IN
                       ('resolved', 'missing', 'invalidated', 'abstained', 'expired', 'void')),
    endpoint_obs_id    INTEGER REFERENCES observations (id),
    endpoint_price     REAL,
    realized_return    REAL,
    realized_direction TEXT CHECK (realized_direction IS NULL OR realized_direction IN ('up', 'down', 'neutral')),
    is_correct         INTEGER CHECK (is_correct IS NULL OR is_correct IN (0, 1)),
    evaluated_at       TEXT NOT NULL,
    note               TEXT,
    CHECK (status = 'resolved' OR (is_correct IS NULL AND realized_direction IS NULL))
);

INSERT INTO forecast_outcomes_v3 (forecast_id, status, endpoint_obs_id, endpoint_price, realized_return,
                                  realized_direction, is_correct, evaluated_at, note)
SELECT forecast_id, status, endpoint_obs_id, endpoint_price, realized_return,
       realized_direction, is_correct, evaluated_at, note
FROM forecast_outcomes;

DROP TABLE forecast_outcomes;
ALTER TABLE forecast_outcomes_v3 RENAME TO forecast_outcomes;

CREATE TRIGGER outcomes_no_update BEFORE UPDATE ON forecast_outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are immutable'); END;
CREATE TRIGGER outcomes_no_delete BEFORE DELETE ON forecast_outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are immutable'); END;
