ALTER TABLE outbox_events ADD COLUMN processed_at TEXT;
ALTER TABLE outbox_events ADD COLUMN last_error_code TEXT;
ALTER TABLE outbox_events ADD COLUMN last_error_type TEXT;
CREATE INDEX idx_outbox_due ON outbox_events(status,next_retry_at);
CREATE TABLE outbox_consumptions (
    event_id TEXT NOT NULL REFERENCES outbox_events(id) ON DELETE CASCADE,
    consumer TEXT NOT NULL,
    processed_at TEXT NOT NULL,
    PRIMARY KEY(event_id,consumer)
);
