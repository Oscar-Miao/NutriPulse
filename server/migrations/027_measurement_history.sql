ALTER TABLE body_measurements ADD COLUMN idempotency_key TEXT;
ALTER TABLE body_measurements ADD COLUMN input_hash TEXT;
CREATE UNIQUE INDEX uq_measurement_request ON body_measurements(user_id,idempotency_key)
  WHERE idempotency_key IS NOT NULL;
