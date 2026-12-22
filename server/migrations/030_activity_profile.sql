ALTER TABLE profiles ADD COLUMN occupation_activity TEXT
  CHECK(occupation_activity IS NULL OR occupation_activity IN ('seated','standing','walking','physical','mixed'));
ALTER TABLE profiles ADD COLUMN average_steps_per_day INTEGER
  CHECK(average_steps_per_day IS NULL OR (typeof(average_steps_per_day)='integer' AND average_steps_per_day BETWEEN 0 AND 1000000));
ALTER TABLE profiles ADD COLUMN activity_profile_source TEXT
  CHECK(activity_profile_source IS NULL OR activity_profile_source='user_reported');
ALTER TABLE profiles ADD COLUMN activity_profile_updated_at TEXT;
ALTER TABLE profiles ADD COLUMN activity_profile_revision INTEGER NOT NULL DEFAULT 0;
