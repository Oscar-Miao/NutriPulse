ALTER TABLE training_profiles ADD COLUMN goal_type TEXT;
ALTER TABLE training_profiles ADD COLUMN equipment_confirmed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE training_profiles ADD COLUMN pain_notes TEXT;
ALTER TABLE training_profiles ADD COLUMN liked_exercises_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE training_profiles ADD COLUMN avoided_exercises_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE training_plans ADD COLUMN training_goal TEXT;
ALTER TABLE training_plans ADD COLUMN matching_level TEXT;
ALTER TABLE training_plans ADD COLUMN required_equipment_json TEXT;
ALTER TABLE training_plans ADD COLUMN matching_metadata_source TEXT;
ALTER TABLE user_plan_enrollments ADD COLUMN training_snapshot_json TEXT;
ALTER TABLE user_plan_enrollments ADD COLUMN training_snapshot_cleared_at TEXT;
CREATE TABLE plan_enrollment_requests (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  request_key TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  enrollment_id TEXT NOT NULL REFERENCES user_plan_enrollments(id) ON DELETE CASCADE,
  PRIMARY KEY(user_id,request_key)
);

DROP TRIGGER profile_fields_training_ai;
CREATE TRIGGER profile_fields_training_ai AFTER INSERT ON training_profiles BEGIN
  INSERT INTO profile_field_events(id,user_id,field_key,owner_id,group_name,label,value_json,source,
    effective_at,updated_at,verification,event_type,recorded_at)
  VALUES (lower(hex(randomblob(16))),NEW.user_id,'__training_initial',NEW.user_id,'训练偏好','初始记录',
    json_object('training.level',NEW.level,'training.days_per_week',NEW.days_per_week,
      'training.session_minutes',NEW.session_minutes,'training.active_kcal_goal',NEW.active_kcal_goal,
      'training.equipment',json(NEW.equipment_json),'training.limitations',json(NEW.limitations_json),
      'training.goal_type',NEW.goal_type,'training.equipment_confirmed',json(CASE NEW.equipment_confirmed WHEN 1 THEN 'true' ELSE 'false' END),
      'training.pain_notes',NEW.pain_notes,'training.liked_exercises',json(NEW.liked_exercises_json),
      'training.avoided_exercises',json(NEW.avoided_exercises_json)),
    'initial_state',NEW.updated_at,NEW.updated_at,'unverified','initial_state',CURRENT_TIMESTAMP);
END;
