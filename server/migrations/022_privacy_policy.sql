CREATE TABLE privacy_settings (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    agent_sharing_enabled INTEGER NOT NULL DEFAULT 0 CHECK(agent_sharing_enabled IN (0,1)),
    chat_retention_days INTEGER NOT NULL DEFAULT 90 CHECK(chat_retention_days IN (0,30,90)),
    photo_retention_days INTEGER NOT NULL DEFAULT 7 CHECK(photo_retention_days IN (-1,0,7)),
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT INTO privacy_settings(user_id) SELECT id FROM users;
ALTER TABLE chat_sessions ADD COLUMN last_activity_at TEXT;
UPDATE chat_sessions SET last_activity_at=COALESCE(ended_at,started_at);
CREATE INDEX idx_chat_retention ON chat_messages(created_at);
CREATE INDEX idx_agent_retention ON agent_runs(user_id,created_at);
ALTER TABLE agent_tasks ADD COLUMN policy_version INTEGER NOT NULL DEFAULT 0;
