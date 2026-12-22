ALTER TABLE device_samples ADD COLUMN sync_excluded INTEGER NOT NULL DEFAULT 0 CHECK(sync_excluded IN (0,1));
DROP VIEW current_body_measurements;
CREATE VIEW current_body_measurements AS
SELECT b.* FROM body_measurement_heads b WHERE b.device_sample_id IS NULL OR EXISTS (
    SELECT 1 FROM device_samples s WHERE s.id=b.device_sample_id AND s.sample_type='body_weight'
      AND s.sync_excluded=0 AND s.value=b.weight_kg AND measurement_time_key(s.start_at) IS b.measured_at_key);
CREATE TRIGGER measurement_sync_exclusion_update AFTER UPDATE OF sync_excluded ON device_samples
WHEN NEW.sample_type IN ('body_weight','body_fat') AND NEW.sync_excluded!=OLD.sync_excluded BEGIN
    UPDATE measurement_history_versions SET revision=revision+1
      WHERE user_id=(SELECT user_id FROM device_connections WHERE id=NEW.connection_id);
    UPDATE device_connections SET body_history_revision=body_history_revision+1 WHERE id=NEW.connection_id;
END;
CREATE TABLE device_body_sync_states (
    connection_id TEXT NOT NULL REFERENCES device_connections(id) ON DELETE CASCADE,
    record_type TEXT NOT NULL CHECK(record_type IN ('body_weight','body_fat')),
    revision INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0,
    cursor_json TEXT CHECK(cursor_json IS NULL OR json_valid(cursor_json)),
    status TEXT NOT NULL CHECK(status IN ('NOT_STARTED','PARTIAL','SUCCEEDED')),
    pages INTEGER NOT NULL DEFAULT 0,
    last_page_at TEXT,
    PRIMARY KEY(connection_id,record_type)
);
CREATE TABLE device_body_sync_seen (
    connection_id TEXT NOT NULL REFERENCES device_connections(id) ON DELETE CASCADE,
    record_type TEXT NOT NULL,
    run_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    PRIMARY KEY(connection_id,record_type,run_id,external_id)
);
CREATE TABLE device_body_sync_receipts (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL REFERENCES device_connections(id) ON DELETE CASCADE,
    record_type TEXT NOT NULL,
    privacy_epoch INTEGER NOT NULL,
    sync_generation INTEGER NOT NULL,
    input_hash TEXT NOT NULL,
    result_json TEXT NOT NULL CHECK(json_valid(result_json)),
    created_at TEXT NOT NULL
);
INSERT INTO device_body_sync_states(connection_id,record_type,status)
SELECT id,'body_weight','NOT_STARTED' FROM device_connections WHERE provider='health_connect';
INSERT INTO device_body_sync_states(connection_id,record_type,status)
SELECT id,'body_fat','NOT_STARTED' FROM device_connections WHERE provider='health_connect';
