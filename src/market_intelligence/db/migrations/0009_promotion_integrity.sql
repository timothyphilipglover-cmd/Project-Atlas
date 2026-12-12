-- 0009: promotion integrity (audit A2/A3).
-- Promotion reloads metrics from the evaluation run that produced them, so the run
-- stores its summary, and a finished run can never change afterwards.
-- One active model per (asset class, horizon) scope, read from the model spec:
-- promoting stock/h1 must not retire stock/h5 or crypto models.

ALTER TABLE evaluation_runs ADD COLUMN metrics_json TEXT;
ALTER TABLE evaluation_runs ADD COLUMN comparisons_json TEXT;

CREATE TRIGGER evaluation_runs_write_once BEFORE UPDATE ON evaluation_runs
WHEN OLD.status <> 'running'
  OR NEW.run_id IS NOT OLD.run_id
  OR NEW.criteria_json IS NOT OLD.criteria_json
  OR NEW.manifest_json IS NOT OLD.manifest_json
BEGIN SELECT RAISE(ABORT, 'evaluation runs are write-once: criteria, manifest and results cannot change'); END;

DROP INDEX one_active_per_model;
CREATE UNIQUE INDEX one_active_per_scope ON model_registry (
    json_extract(spec_json, '$.asset_class'), json_extract(spec_json, '$.horizon'))
    WHERE status = 'active';
