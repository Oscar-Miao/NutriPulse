-- 今日决策卡：Agent 主动发现并提议的一次可执行调整（§2.7）。
CREATE TABLE decision_cards (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  local_date TEXT NOT NULL,
  trigger TEXT NOT NULL,
  rule_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  payload_json TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  applied_ref TEXT,
  created_at TEXT NOT NULL,
  decided_at TEXT
);
CREATE INDEX idx_decision_cards_lookup ON decision_cards(user_id, local_date, status);
