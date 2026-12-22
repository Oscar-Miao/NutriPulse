ALTER TABLE profiles ADD COLUMN target_eligibility TEXT NOT NULL DEFAULT 'unknown'
  CHECK(target_eligibility IN ('unknown','eligible','pregnancy_lactation','special_condition'));
ALTER TABLE profiles ADD COLUMN target_eligibility_checked_at TEXT;
ALTER TABLE nutrition_targets ADD COLUMN suspended_at TEXT;

-- Existing users have not supplied an applicability statement. Retain all
-- calculation snapshots, but stop applying them from the local suspension day.
UPDATE nutrition_targets SET suspended_at=strftime('%Y-%m-%dT%H:%M:%S+00:00','now');
