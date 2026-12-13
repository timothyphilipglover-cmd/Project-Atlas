-- 0014: add an explicit user-facing decision without rewriting immutable history.
-- research_state remains the legacy alert/evaluation value; legacy rows were not
-- classified for data eligibility when they were created.
ALTER TABLE forecasts ADD COLUMN decision_state TEXT NOT NULL DEFAULT 'LEGACY'
    CHECK (decision_state IN ('STRONG_BUY', 'STRONG_SELL', 'HOLD', 'NO_ACTION',
                              'INSUFFICIENT_DATA', 'LEGACY'));
