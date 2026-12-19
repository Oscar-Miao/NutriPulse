CREATE TABLE metabolic_calibrations (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  tdee_kcal REAL NOT NULL CHECK(tdee_kcal>0),
  method_version TEXT NOT NULL,
  source_fingerprint TEXT NOT NULL,
  snapshot_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_metabolic_calibration_user ON metabolic_calibrations(user_id,created_at DESC);
ALTER TABLE profiles ADD COLUMN tdee_method TEXT NOT NULL DEFAULT 'activity'
  CHECK(tdee_method IN ('activity','trend'));
ALTER TABLE profiles ADD COLUMN active_calibration_id TEXT REFERENCES metabolic_calibrations(id) ON DELETE SET NULL;
ALTER TABLE nutrition_targets ADD COLUMN calibration_id TEXT REFERENCES metabolic_calibrations(id) ON DELETE CASCADE;
CREATE INDEX idx_target_calibration ON nutrition_targets(calibration_id);

CREATE TABLE metabolic_calibration_measurements (
  calibration_id TEXT NOT NULL REFERENCES metabolic_calibrations(id) ON DELETE CASCADE,
  measurement_id TEXT NOT NULL REFERENCES body_measurements(id) ON DELETE CASCADE,
  PRIMARY KEY(calibration_id,measurement_id)
);
CREATE TABLE metabolic_calibration_meals (
  calibration_id TEXT NOT NULL REFERENCES metabolic_calibrations(id) ON DELETE CASCADE,
  meal_id TEXT NOT NULL REFERENCES meals(id) ON DELETE CASCADE,
  PRIMARY KEY(calibration_id,meal_id)
);
CREATE INDEX idx_calibration_measurement_source ON metabolic_calibration_measurements(measurement_id);
CREATE INDEX idx_calibration_meal_source ON metabolic_calibration_meals(meal_id);
CREATE TRIGGER calibration_measurement_bd BEFORE DELETE ON body_measurements BEGIN
  DELETE FROM metabolic_calibrations WHERE id IN
    (SELECT calibration_id FROM metabolic_calibration_measurements WHERE measurement_id=OLD.id);
END;
CREATE TRIGGER calibration_meal_bd BEFORE DELETE ON meals BEGIN
  DELETE FROM metabolic_calibrations WHERE id IN
    (SELECT calibration_id FROM metabolic_calibration_meals WHERE meal_id=OLD.id);
END;
CREATE TRIGGER calibration_bd BEFORE DELETE ON metabolic_calibrations BEGIN
  UPDATE profiles SET active_calibration_id=NULL,profile_version=profile_version+1,updated_at=CURRENT_TIMESTAMP
    WHERE active_calibration_id=OLD.id;
END;
