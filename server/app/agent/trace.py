"""Multi-agent execution trace entities and SQLite repository (Report 16.5 / 16.6)."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass

from app.infrastructure.db.database import connect, transaction
from app.shared.util import current_user_id, as_json, new_id, utc_now


@dataclass(frozen=True)
class TraceStep:
    agent: str
    action: str
    summary: str
    passed: bool | None = None
    round_no: int = 1
    details: dict | None = None

    def to_dict(self) -> dict:
        data = asdict(self)
        if data["details"] is None:
            del data["details"]
        if data["passed"] is None:
            del data["passed"]
        return data


@dataclass(frozen=True)
class AgentTrace:
    id: str
    trace_type: str
    ref_id: str | None
    steps: tuple[TraceStep, ...]
    rounds: int = 1
    degraded_reason: str | None = None
    model_name: str | None = None
    cache_hit: bool = False
    latency_ms: int = 0
    created_at: str | None = None

    def to_view(self) -> dict:
        return {
            "id": self.id,
            "trace_type": self.trace_type,
            "ref_id": self.ref_id,
            "steps": [step.to_dict() for step in self.steps],
            "rounds": self.rounds,
            "degraded_reason": self.degraded_reason,
            "model_name": self.model_name,
            "cache_hit": self.cache_hit,
            "latency_ms": self.latency_ms,
            "created_at": self.created_at,
        }


class TraceRepository:
    """Encapsulates persistence and metrics aggregation for agent_traces."""

    def _ensure_table(self, db: sqlite3.Connection) -> None:
        db.execute(
            """CREATE TABLE IF NOT EXISTS agent_traces (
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
            )"""
        )

    def save(self, trace: AgentTrace, user_id: str | None = None) -> AgentTrace:
        uid = user_id or current_user_id()
        created_at = trace.created_at or utc_now()
        stored = AgentTrace(
            id=trace.id or new_id(),
            trace_type=trace.trace_type,
            ref_id=trace.ref_id,
            steps=trace.steps,
            rounds=trace.rounds,
            degraded_reason=trace.degraded_reason,
            model_name=trace.model_name,
            cache_hit=trace.cache_hit,
            latency_ms=trace.latency_ms,
            created_at=created_at,
        )
        with transaction() as db:
            self._ensure_table(db)
            db.execute(
                """INSERT INTO agent_traces(
                    id, user_id, trace_type, ref_id, steps_json, rounds,
                    degraded_reason, model_name, cache_hit, latency_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    stored.id,
                    uid,
                    stored.trace_type,
                    stored.ref_id,
                    as_json([s.to_dict() for s in stored.steps]),
                    stored.rounds,
                    stored.degraded_reason,
                    stored.model_name,
                    1 if stored.cache_hit else 0,
                    max(0, int(stored.latency_ms)),
                    created_at,
                ),
            )
        return stored

    @staticmethod
    def _row_to_view(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "trace_type": row["trace_type"],
            "ref_id": row["ref_id"],
            "steps": json.loads(row["steps_json"]),
            "rounds": int(row["rounds"]),
            "degraded_reason": row["degraded_reason"],
            "model_name": row["model_name"],
            "cache_hit": bool(row["cache_hit"]),
            "latency_ms": int(row["latency_ms"]),
            "created_at": row["created_at"],
        }

    def list_recent(self, limit: int = 20, user_id: str | None = None) -> list[dict]:
        uid = user_id or current_user_id()
        safe_limit = max(1, min(100, int(limit)))
        with connect() as db:
            self._ensure_table(db)
            rows = db.execute(
                "SELECT * FROM agent_traces WHERE user_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (uid, safe_limit),
            ).fetchall()
        return [self._row_to_view(r) for r in rows]

    def latest_for_ref(self, ref_id: str, user_id: str | None = None) -> dict | None:
        if not ref_id:
            return None
        uid = user_id or current_user_id()
        with connect() as db:
            self._ensure_table(db)
            row = db.execute(
                "SELECT * FROM agent_traces WHERE user_id=? AND ref_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (uid, ref_id),
            ).fetchone()
        return self._row_to_view(row) if row is not None else None

    def metrics(self, user_id: str | None = None) -> dict:
        uid = user_id or current_user_id()
        with connect() as db:
            self._ensure_table(db)
            rows = db.execute(
                "SELECT trace_type, rounds, degraded_reason, cache_hit, latency_ms FROM agent_traces WHERE user_id=?",
                (uid,),
            ).fetchall()
        total = len(rows)
        latencies = sorted(int(r["latency_ms"]) for r in rows)
        p50 = latencies[len(latencies) // 2] if latencies else 0
        p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0
        degraded = sum(1 for r in rows if r["degraded_reason"])
        cache_hits = sum(1 for r in rows if r["cache_hit"])
        avg_rounds = round(sum(int(r["rounds"]) for r in rows) / total, 2) if total else 0.0
        return {
            "total_traces": total,
            "avg_rounds": avg_rounds,
            "degraded_count": degraded,
            "degraded_rate": round(degraded / total, 4) if total else 0.0,
            "cache_hit_count": cache_hits,
            "cache_hit_rate": round(cache_hits / total, 4) if total else 0.0,
            "latency_p50_ms": p50,
            "latency_p95_ms": p95,
        }
