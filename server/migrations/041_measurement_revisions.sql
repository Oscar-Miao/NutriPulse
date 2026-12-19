ALTER TABLE body_measurements ADD COLUMN source_revision INTEGER NOT NULL DEFAULT 0 CHECK(source_revision>=0);
ALTER TABLE body_measurements ADD COLUMN replaces_measurement_id TEXT REFERENCES body_measurements(id) ON DELETE SET NULL;
ALTER TABLE body_measurements ADD COLUMN weight_source_version_id TEXT REFERENCES device_body_sample_versions(id) ON DELETE SET NULL;
ALTER TABLE body_measurements ADD COLUMN fat_source_version_id TEXT REFERENCES device_body_sample_versions(id) ON DELETE SET NULL;
CREATE UNIQUE INDEX uq_measurement_replacement ON body_measurements(replaces_measurement_id)
    WHERE replaces_measurement_id IS NOT NULL;
CREATE INDEX idx_measurement_source_revision ON body_measurements(user_id,device_sample_id,source_revision);

-- Associate only current source snapshots whose value and actual clock match.
-- Do not manufacture older projections or a revision chain at upgrade.
UPDATE body_measurements SET weight_source_version_id=(
    SELECT h.id FROM device_body_sample_versions h WHERE h.sample_id=body_measurements.device_sample_id
      AND json_extract(h.snapshot_json,'$.sample_type')='body_weight'
      AND json_extract(h.snapshot_json,'$.value')=body_measurements.weight_kg
      AND measurement_time_key(json_extract(h.snapshot_json,'$.start_at'))=body_measurements.measured_at_key
    ORDER BY h.revision DESC LIMIT 1)
WHERE device_sample_id IS NOT NULL;
UPDATE body_measurements SET fat_source_version_id=(
    SELECT h.id FROM profile_field_events e JOIN device_body_sample_versions h ON h.sample_id=e.sample_id
    WHERE e.user_id=body_measurements.user_id AND e.owner_id=body_measurements.id
      AND e.field_key='measurement.body_fat_pct' AND e.rowid=(
        SELECT MAX(p.rowid) FROM profile_field_events p WHERE p.user_id=e.user_id
          AND p.owner_id=e.owner_id AND p.field_key=e.field_key)
      AND json_extract(e.value_json,'$')=body_measurements.body_fat_pct
      AND json_extract(h.snapshot_json,'$.sample_type')='body_fat'
      AND json_extract(h.snapshot_json,'$.value')=body_measurements.body_fat_pct
      AND measurement_time_key(json_extract(h.snapshot_json,'$.start_at'))=measurement_time_key(e.effective_at)
    ORDER BY h.revision DESC LIMIT 1)
WHERE device_sample_id IS NOT NULL AND body_fat_pct IS NOT NULL;

CREATE VIEW body_measurement_heads AS
SELECT b.rowid AS sequence,b.* FROM body_measurements b
WHERE b.device_sample_id IS NULL OR NOT EXISTS (
    SELECT 1 FROM body_measurements newer WHERE newer.user_id=b.user_id
      AND newer.device_sample_id=b.device_sample_id
      AND (newer.source_revision>b.source_revision
        OR (newer.source_revision=b.source_revision AND newer.rowid>b.rowid)));

CREATE VIEW current_body_measurements AS
SELECT b.* FROM body_measurement_heads b WHERE b.device_sample_id IS NULL OR EXISTS (
    SELECT 1 FROM device_samples s WHERE s.id=b.device_sample_id AND s.sample_type='body_weight'
      AND s.value=b.weight_kg AND measurement_time_key(s.start_at) IS b.measured_at_key);

CREATE TRIGGER measurement_revision_insert BEFORE INSERT ON body_measurements
WHEN NEW.device_sample_id IS NOT NULL BEGIN
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM body_measurement_heads current WHERE current.user_id=NEW.user_id
          AND current.device_sample_id=NEW.device_sample_id)
      AND NOT EXISTS (
        SELECT 1 FROM body_measurement_heads current WHERE current.id=NEW.replaces_measurement_id
          AND current.user_id=NEW.user_id AND current.device_sample_id=NEW.device_sample_id
          AND current.source_type=NEW.source_type AND NEW.source_revision=current.source_revision+1)
      THEN RAISE(ABORT,'MEASUREMENT_REVISION_CONFLICT') END;
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM body_measurements current WHERE current.user_id=NEW.user_id
          AND current.device_sample_id=NEW.device_sample_id)
      AND (NEW.source_revision!=0 OR NEW.replaces_measurement_id IS NOT NULL)
      THEN RAISE(ABORT,'MEASUREMENT_REVISION_CONFLICT') END;
END;

CREATE TRIGGER measurement_source_history_update AFTER UPDATE OF value,start_at,local_date,source_metadata_json
ON device_samples WHEN NEW.sample_type IN ('body_weight','body_fat') BEGIN
    UPDATE measurement_history_versions SET revision=revision+1
      WHERE user_id=(SELECT user_id FROM device_connections WHERE id=NEW.connection_id);
END;

-- Privacy erasure may redact a deleted fat source while retaining its weight.
-- Normal revisions must append. Derived key/FK metadata can still be maintained.
CREATE TRIGGER measurement_values_append_only BEFORE UPDATE OF
    id,user_id,measured_at,weight_kg,body_fat_pct,waist_cm,source_type,device_sample_id,source_revision,created_at
ON body_measurements
WHEN NEW.id IS NOT OLD.id OR NEW.user_id IS NOT OLD.user_id
  OR NEW.measured_at IS NOT OLD.measured_at OR NEW.weight_kg IS NOT OLD.weight_kg
  OR NEW.waist_cm IS NOT OLD.waist_cm OR NEW.source_type IS NOT OLD.source_type
  OR NEW.device_sample_id IS NOT OLD.device_sample_id OR NEW.source_revision IS NOT OLD.source_revision
  OR NEW.created_at IS NOT OLD.created_at
  OR (NEW.body_fat_pct IS NOT OLD.body_fat_pct AND NEW.body_fat_pct IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT,'MEASUREMENT_HISTORY_IS_APPEND_ONLY');
END;
