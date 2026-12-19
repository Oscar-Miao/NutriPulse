ALTER TABLE body_measurements ADD COLUMN measured_at_key TEXT;
UPDATE body_measurements SET measured_at_key=measurement_time_key(measured_at);
DROP INDEX idx_measurement_history_instant;
CREATE INDEX idx_measurement_history_instant ON body_measurements(user_id,measured_at_key DESC);
CREATE INDEX idx_measurement_source_instant ON body_measurements(user_id,source_type,measured_at_key);

-- Old duplicate groups remain intact. Future writes cannot enlarge them.
CREATE TRIGGER unique_manual_measurement_insert BEFORE INSERT ON body_measurements
WHEN NEW.source_type='manual' AND measurement_time_key(NEW.measured_at) IS NOT NULL
AND EXISTS (SELECT 1 FROM body_measurements WHERE user_id=NEW.user_id AND source_type='manual'
    AND measured_at_key=measurement_time_key(NEW.measured_at)) BEGIN
    SELECT RAISE(ABORT,'MANUAL_MEASUREMENT_TIME_CONFLICT');
END;
CREATE TRIGGER unique_manual_measurement_update BEFORE UPDATE OF measured_at,source_type,user_id ON body_measurements
WHEN NEW.source_type='manual' AND measurement_time_key(NEW.measured_at) IS NOT NULL
AND EXISTS (SELECT 1 FROM body_measurements WHERE user_id=NEW.user_id AND source_type='manual'
    AND id!=OLD.id AND measured_at_key=measurement_time_key(NEW.measured_at)) BEGIN
    SELECT RAISE(ABORT,'MANUAL_MEASUREMENT_TIME_CONFLICT');
END;
CREATE TRIGGER materialize_measurement_insert AFTER INSERT ON body_measurements BEGIN
    UPDATE body_measurements SET measured_at_key=measurement_time_key(NEW.measured_at) WHERE id=NEW.id;
END;
CREATE TRIGGER materialize_measurement_update AFTER UPDATE OF measured_at ON body_measurements BEGIN
    UPDATE body_measurements SET measured_at_key=measurement_time_key(NEW.measured_at) WHERE id=NEW.id;
END;
