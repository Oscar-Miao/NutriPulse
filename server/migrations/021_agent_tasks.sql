CREATE TABLE agent_tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('food_vision','food_chat')),
    scope_key TEXT NOT NULL,
    resource_id TEXT,
    resource_attempt_id TEXT,
    idempotency_key TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('QUEUED','PROCESSING','SUCCEEDED','FAILED','CANCELLED','TIMED_OUT')),
    result_json TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE(user_id,idempotency_key)
);
CREATE UNIQUE INDEX idx_agent_task_active_scope ON agent_tasks(user_id,kind,scope_key)
    WHERE status IN ('QUEUED','PROCESSING');
