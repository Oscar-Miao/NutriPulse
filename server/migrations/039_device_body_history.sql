ALTER TABLE device_samples ADD COLUMN source_metadata_json TEXT
    CHECK(source_metadata_json IS NULL OR json_valid(source_metadata_json));
ALTER TABLE device_connections ADD COLUMN body_history_revision INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX uq_device_body_origin_record ON device_samples(connection_id,
    json_extract(source_metadata_json,'$.app_id'),json_extract(source_metadata_json,'$.record_id'))
    WHERE sample_type IN ('body_weight','body_fat')
      AND json_extract(source_metadata_json,'$.app_id') IS NOT NULL
      AND json_extract(source_metadata_json,'$.record_id') IS NOT NULL;
CREATE TABLE device_body_sample_versions (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    connection_id TEXT NOT NULL REFERENCES device_connections(id) ON DELETE CASCADE,
    sample_id TEXT NOT NULL REFERENCES device_samples(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision>=0),
    snapshot_json TEXT NOT NULL CHECK(json_valid(snapshot_json)),
    input_hash TEXT,
    capture_kind TEXT NOT NULL CHECK(capture_kind IN ('migration_baseline','received')),
    received_at TEXT,
    UNIQUE(sample_id,revision)
);
CREATE INDEX idx_device_body_history ON device_body_sample_versions(connection_id,sequence DESC);
CREATE TRIGGER device_body_versions_no_update BEFORE UPDATE ON device_body_sample_versions BEGIN
    SELECT RAISE(ABORT,'BODY_SAMPLE_HISTORY_IS_APPEND_ONLY');
END;
CREATE TRIGGER device_body_history_insert AFTER INSERT ON device_body_sample_versions BEGIN
    UPDATE device_connections SET body_history_revision=body_history_revision+1 WHERE id=NEW.connection_id;
END;
CREATE TRIGGER device_body_history_delete AFTER DELETE ON device_body_sample_versions BEGIN
    UPDATE device_connections SET body_history_revision=body_history_revision+1 WHERE id=OLD.connection_id;
END;
-- Keep only what is known at upgrade, without inventing prior values or times.
INSERT INTO device_body_sample_versions(id,connection_id,sample_id,revision,snapshot_json,capture_kind)
SELECT lower(hex(randomblob(16))),connection_id,id,0,
    json_object('external_id',external_id,'sample_type',sample_type,'start_at',start_at,
                'end_at',end_at,'local_date',local_date,'value',value,'unit',unit,'source_metadata',NULL),
    'migration_baseline'
FROM device_samples WHERE sample_type IN ('body_weight','body_fat');
