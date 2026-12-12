-- 0010: explicit 'expired' outcome status (audit A8; spec §14 reports expired separately).
-- missing = the endpoint bar is absent although the source has later bars (a gap);
-- expired = after the grace period the source has no bar at or after the endpoint.
-- SQLite cannot alter a CHECK constraint, so the table is rebuilt with identical
-- columns and rows, and its immutability triggers are recreated.

CREATE TABLE forecast_outcomes_v2 (
    forecast_id        TEXT PRIMARY KEY REFERENCES forecasts (forecast_id),
    status             TEXT NOT NULL CHECK (status IN ('resolved', 'missing', 'invalidated', 'abstained', 'expired')),
    endpoint_obs_id    INTEGER REFERENCES observations (id),
    endpoint_price     REAL,
    realized_return    REAL,
    realized_direction TEXT CHECK (realized_direction IS NULL OR realized_direction IN ('up', 'down', 'neutral')),
    is_correct         INTEGER CHECK (is_correct IS NULL OR is_correct IN (0, 1)),
    evaluated_at       TEXT NOT NULL,
    note               TEXT,
    CHECK (status = 'resolved' OR (is_correct IS NULL AND realized_direction IS NULL))
);

INSERT INTO forecast_outcomes_v2 (forecast_id, status, endpoint_obs_id, endpoint_price, realized_return,
                                  realized_direction, is_correct, evaluated_at, note)
SELECT forecast_id, status, endpoint_obs_id, endpoint_price, realized_return,
       realized_direction, is_correct, evaluated_at, note
FROM forecast_outcomes;

DROP TABLE forecast_outcomes;
ALTER TABLE forecast_outcomes_v2 RENAME TO forecast_outcomes;

CREATE TRIGGER outcomes_no_update BEFORE UPDATE ON forecast_outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are immutable'); END;
CREATE TRIGGER outcomes_no_delete BEFORE DELETE ON forecast_outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are immutable'); END;
