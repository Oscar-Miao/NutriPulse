-- 044: LLM structured response cache (supports CachedModelProvider decorator & 16.6 metrics)
CREATE TABLE IF NOT EXISTS agent_response_cache (
    cache_key TEXT PRIMARY KEY,
    agent_type TEXT NOT NULL,
    model TEXT NOT NULL,
    response_json TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_cache_expires ON agent_response_cache(expires_at);
CREATE INDEX IF NOT EXISTS idx_agent_cache_type ON agent_response_cache(agent_type);
