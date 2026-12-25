-- 046: Multi-agent execution traces (Perception -> Planner -> SafetyCritic rounds & degradation audit)
CREATE TABLE IF NOT EXISTS agent_traces (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    trace_type TEXT NOT NULL,
    ref_id TEXT,
    steps_json TEXT NOT NULL,
    rounds INTEGER NOT NULL DEFAULT 1,
    degraded_reason TEXT,
    model_name TEXT,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_agent_traces_user_time ON agent_traces(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_traces_ref ON agent_traces(user_id, ref_id);
