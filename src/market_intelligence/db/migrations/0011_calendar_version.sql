-- Calendar version on forecasts (milestone: versioned calendars, 2026-12-12).
-- NULL on rows written before this migration: they resolve with the frozen cal-v1
-- calendars, so historic forecasts keep their original semantics. Rows are not edited.
ALTER TABLE forecasts ADD COLUMN calendar_version TEXT;
