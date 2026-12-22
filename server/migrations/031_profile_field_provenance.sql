CREATE TABLE profile_field_events (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  field_key TEXT NOT NULL,
  owner_id TEXT NOT NULL,
  group_name TEXT NOT NULL,
  label TEXT NOT NULL,
  unit TEXT,
  value_json TEXT NOT NULL,
  source TEXT NOT NULL,
  source_ref TEXT,
  effective_at TEXT,
  updated_at TEXT,
  verification TEXT NOT NULL,
  reviewed_at TEXT,
  time_issue TEXT,
  event_type TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  measurement_id TEXT REFERENCES body_measurements(id) ON DELETE CASCADE,
  goal_id TEXT REFERENCES goals(id) ON DELETE CASCADE,
  target_id TEXT REFERENCES nutrition_targets(id) ON DELETE CASCADE,
  calibration_id TEXT REFERENCES metabolic_calibrations(id) ON DELETE CASCADE,
  connection_id TEXT REFERENCES device_connections(id) ON DELETE CASCADE,
  sample_id TEXT REFERENCES device_samples(id) ON DELETE CASCADE
);
CREATE INDEX idx_profile_field_current ON profile_field_events(user_id,owner_id,field_key);
CREATE INDEX idx_profile_field_history ON profile_field_events(user_id,field_key);
CREATE INDEX idx_profile_field_measurement ON profile_field_events(measurement_id);
CREATE INDEX idx_profile_field_target ON profile_field_events(target_id);
CREATE INDEX idx_profile_field_calibration ON profile_field_events(calibration_id);
CREATE INDEX idx_profile_field_connection ON profile_field_events(connection_id);
CREATE INDEX idx_profile_field_sample ON profile_field_events(sample_id);
CREATE TRIGGER profile_fields_user_ai AFTER INSERT ON users BEGIN
  INSERT INTO profile_field_events(id,user_id,field_key,owner_id,group_name,label,value_json,source,
    effective_at,updated_at,verification,event_type,recorded_at)
  VALUES (lower(hex(randomblob(16))),NEW.id,'__user_initial',NEW.id,'基础档案','初始记录',
    json_object('profile.display_name',NEW.display_name,'profile.timezone',NEW.timezone),
    'initial_state',NEW.created_at,NEW.created_at,'unverified','initial_state',CURRENT_TIMESTAMP);
END;
CREATE TRIGGER profile_fields_profile_ai AFTER INSERT ON profiles BEGIN
  INSERT INTO profile_field_events(id,user_id,field_key,owner_id,group_name,label,value_json,source,
    effective_at,updated_at,verification,event_type,recorded_at)
  VALUES (lower(hex(randomblob(16))),NEW.user_id,'__profile_initial',NEW.user_id,'基础档案','初始记录',
    json_object('profile.birth_date',NEW.birth_date,'profile.formula_sex',NEW.formula_sex,
      'profile.height_cm',NEW.height_cm,'profile.activity_level',NEW.activity_level,
      'profile.occupation_activity',NEW.occupation_activity,'profile.average_steps_per_day',NEW.average_steps_per_day,
      'metabolism.bmr_method',NEW.bmr_method,'metabolism.manual_bmr_kcal',NEW.manual_bmr_kcal,
      'metabolism.activity_factor_override',NEW.activity_factor_override,
      'metabolism.target_eligibility',NEW.target_eligibility,'metabolism.tdee_method',NEW.tdee_method,
      'lock.kcal',json_extract(NEW.target_locks_json,'$.kcal'),
      'lock.carb_g',json_extract(NEW.target_locks_json,'$.carb_g'),
      'lock.protein_g',json_extract(NEW.target_locks_json,'$.protein_g'),
      'lock.fat_g',json_extract(NEW.target_locks_json,'$.fat_g'),
      'lock.fiber_g',json_extract(NEW.target_locks_json,'$.fiber_g'),
      'lock.water_ml',json_extract(NEW.target_locks_json,'$.water_ml')),
    'initial_state',NEW.updated_at,NEW.updated_at,'unverified','initial_state',CURRENT_TIMESTAMP);
END;
CREATE TRIGGER profile_fields_training_ai AFTER INSERT ON training_profiles BEGIN
  INSERT INTO profile_field_events(id,user_id,field_key,owner_id,group_name,label,value_json,source,
    effective_at,updated_at,verification,event_type,recorded_at)
  VALUES (lower(hex(randomblob(16))),NEW.user_id,'__training_initial',NEW.user_id,'训练偏好','初始记录',
    json_object('training.level',NEW.level,'training.days_per_week',NEW.days_per_week,
      'training.session_minutes',NEW.session_minutes,'training.active_kcal_goal',NEW.active_kcal_goal,
      'training.equipment',json(NEW.equipment_json),'training.limitations',json(NEW.limitations_json)),
    'initial_state',NEW.updated_at,NEW.updated_at,'unverified','initial_state',CURRENT_TIMESTAMP);
END;
CREATE TRIGGER profile_fields_privacy_ai AFTER INSERT ON privacy_settings BEGIN
  INSERT INTO profile_field_events(id,user_id,field_key,owner_id,group_name,label,value_json,source,
    effective_at,updated_at,verification,event_type,recorded_at)
  VALUES (lower(hex(randomblob(16))),NEW.user_id,'__privacy_initial',NEW.user_id,'隐私','初始记录',
    json_object('privacy.agent_sharing_enabled',json(CASE NEW.agent_sharing_enabled WHEN 1 THEN 'true' ELSE 'false' END),
      'privacy.chat_retention_days',NEW.chat_retention_days,'privacy.photo_retention_days',NEW.photo_retention_days),
    'initial_state',NEW.updated_at,NEW.updated_at,'unverified','initial_state',CURRENT_TIMESTAMP);
END;
CREATE TABLE metabolic_calibration_source_samples (
  calibration_id TEXT NOT NULL REFERENCES metabolic_calibrations(id) ON DELETE CASCADE,
  sample_id TEXT NOT NULL REFERENCES device_samples(id) ON DELETE CASCADE,
  PRIMARY KEY(calibration_id,sample_id)
);
CREATE INDEX idx_calibration_source_sample ON metabolic_calibration_source_samples(sample_id);
CREATE TRIGGER device_sample_provenance_bd BEFORE DELETE ON device_samples BEGIN
  DELETE FROM metabolic_calibrations WHERE id IN
    (SELECT calibration_id FROM metabolic_calibration_source_samples WHERE sample_id=OLD.id);
  DELETE FROM nutrition_targets WHERE measurement_id IN
    (SELECT id FROM body_measurements WHERE device_sample_id=OLD.id);
  DELETE FROM body_measurements WHERE device_sample_id=OLD.id;
  UPDATE body_measurements SET body_fat_pct=NULL WHERE id IN (
    SELECT e.measurement_id FROM profile_field_events e
    WHERE e.field_key='measurement.body_fat_pct' AND e.sample_id=OLD.id AND e.rowid=(
      SELECT MAX(current.rowid) FROM profile_field_events current
      WHERE current.user_id=e.user_id AND current.field_key=e.field_key AND current.owner_id=e.owner_id));
END;
