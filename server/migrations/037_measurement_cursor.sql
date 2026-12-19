CREATE TABLE measurement_history_versions (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0)
);
INSERT INTO measurement_history_versions(user_id) SELECT id FROM users;
CREATE TRIGGER measurement_history_user AFTER INSERT ON users BEGIN
    INSERT INTO measurement_history_versions(user_id) VALUES (NEW.id);
END;
CREATE TRIGGER measurement_history_insert AFTER INSERT ON body_measurements BEGIN
    UPDATE measurement_history_versions SET revision=revision+1 WHERE user_id=NEW.user_id;
END;
CREATE TRIGGER measurement_history_update AFTER UPDATE ON body_measurements BEGIN
    UPDATE measurement_history_versions SET revision=revision+1 WHERE user_id IN (OLD.user_id,NEW.user_id);
END;
CREATE TRIGGER measurement_history_delete AFTER DELETE ON body_measurements BEGIN
    UPDATE measurement_history_versions SET revision=revision+1 WHERE user_id=OLD.user_id;
END;
-- Device fat timestamps/provenance affect the comparison shown in history.
CREATE TRIGGER measurement_history_field_insert AFTER INSERT ON profile_field_events
WHEN NEW.field_key LIKE 'measurement.%' BEGIN
    UPDATE measurement_history_versions SET revision=revision+1 WHERE user_id=NEW.user_id;
END;
CREATE TRIGGER measurement_history_field_delete AFTER DELETE ON profile_field_events
WHEN OLD.field_key LIKE 'measurement.%' BEGIN
    UPDATE measurement_history_versions SET revision=revision+1 WHERE user_id=OLD.user_id;
END;
CREATE TRIGGER measurement_history_field_update AFTER UPDATE ON profile_field_events
WHEN OLD.field_key LIKE 'measurement.%' OR NEW.field_key LIKE 'measurement.%' BEGIN
    UPDATE measurement_history_versions SET revision=revision+1 WHERE user_id IN (OLD.user_id,NEW.user_id);
END;
CREATE INDEX idx_measurement_history_instant ON body_measurements(user_id,julianday(measured_at) DESC);
