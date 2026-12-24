-- 045: Daily 1-second context check-in (Layer 1 working memory) & long-term episodic memory (Layer 3)
CREATE TABLE IF NOT EXISTS daily_checkins (
    user_id TEXT NOT NULL,
    local_date TEXT NOT NULL,
    energy_level INTEGER NOT NULL CHECK(energy_level IN (1, 2, 3)),
    tags_json TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    weather_json TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, local_date)
);

CREATE TABLE IF NOT EXISTS agent_memories (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL CHECK(category IN ('preference', 'constraint', 'feedback', 'pattern')),
    summary TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    confidence REAL NOT NULL DEFAULT 0.8 CHECK(confidence >= 0 AND confidence <= 1),
    source TEXT NOT NULL DEFAULT 'agent',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_agent_memories_user_time ON agent_memories(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_memories_category ON agent_memories(user_id, category);
