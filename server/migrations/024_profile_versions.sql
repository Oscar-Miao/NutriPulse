ALTER TABLE profiles ADD COLUMN preferences_revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE profiles ADD COLUMN preferences_updated_at TEXT;
ALTER TABLE training_profiles ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;
