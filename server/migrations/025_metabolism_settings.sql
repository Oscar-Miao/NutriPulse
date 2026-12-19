ALTER TABLE profiles ADD COLUMN bmr_method TEXT NOT NULL DEFAULT 'mifflin'
    CHECK (bmr_method IN ('mifflin', 'manual'));
ALTER TABLE profiles ADD COLUMN manual_bmr_kcal REAL;
ALTER TABLE profiles ADD COLUMN activity_factor_override REAL;
ALTER TABLE profiles ADD COLUMN target_locks_json TEXT NOT NULL DEFAULT '{}';
