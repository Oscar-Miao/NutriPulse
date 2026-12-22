-- Legacy entries have no claimed request or calculation evidence.
ALTER TABLE workout_sessions ADD COLUMN request_hash TEXT;
ALTER TABLE workout_sessions ADD COLUMN calculation_inputs_json TEXT;

CREATE INDEX idx_workout_measurement_inputs ON workout_sessions(
    user_id,json_extract(calculation_inputs_json,'$.measurement_id'))
    WHERE calculation_inputs_json IS NOT NULL;

-- Source erasure also removes frozen body-weight copies in retained workouts.
CREATE TRIGGER erase_workout_measurement_inputs AFTER DELETE ON body_measurements
BEGIN
    UPDATE workout_sessions SET calculation_inputs_json=NULL
    WHERE user_id=OLD.user_id AND calculation_inputs_json IS NOT NULL
        AND json_extract(calculation_inputs_json,'$.measurement_id')=OLD.id;
END;
