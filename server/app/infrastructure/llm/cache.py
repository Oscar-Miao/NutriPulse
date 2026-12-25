"""SQLite-backed Decorator Pattern cache for ModelProvider."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from app.infrastructure.agent.operation import AgentOperation
from app.infrastructure.agent.provider import ModelProvider
from app.infrastructure.db.database import connect, transaction
from app.shared.util import as_json, utc_now


class CacheRepository:
    """Encapsulates SQLite access for agent_response_cache."""

    def _ensure_table(self, db: sqlite3.Connection) -> None:
        db.execute(
            """CREATE TABLE IF NOT EXISTS agent_response_cache (
                cache_key TEXT PRIMARY KEY,
                agent_type TEXT NOT NULL,
                model TEXT NOT NULL,
                response_json TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 0,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                expires_at TEXT NOT NULL
            )"""
        )

    def get(self, cache_key: str) -> dict | None:
        now = utc_now()
        with transaction() as db:
            self._ensure_table(db)
            row = db.execute(
                "SELECT response_json, expires_at FROM agent_response_cache WHERE cache_key=?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= now:
                db.execute("DELETE FROM agent_response_cache WHERE cache_key=?", (cache_key,))
                return None
            db.execute(
                "UPDATE agent_response_cache SET hit_count = hit_count + 1 WHERE cache_key=?",
                (cache_key,),
            )
            return json.loads(row["response_json"])

    def put(self, cache_key: str, agent_type: str, model: str, response: dict, ttl_sec: int, latency_ms: int) -> None:
        if ttl_sec <= 0:
            return
        now_dt = datetime.now(timezone.utc)
        expires_at = (now_dt + timedelta(seconds=ttl_sec)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with transaction() as db:
            self._ensure_table(db)
            db.execute(
                """INSERT INTO agent_response_cache(cache_key, agent_type, model, response_json, hit_count, latency_ms, created_at, expires_at)
                   VALUES (?, ?, ?, ?, 0, ?, ?, ?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                       model=excluded.model,
                       response_json=excluded.response_json,
                       latency_ms=excluded.latency_ms,
                       created_at=excluded.created_at,
                       expires_at=excluded.expires_at""",
                (cache_key, agent_type, model, as_json(response), max(0, int(latency_ms)), utc_now(), expires_at),
            )

    def purge_expired(self) -> int:
        with transaction() as db:
            self._ensure_table(db)
            return db.execute("DELETE FROM agent_response_cache WHERE expires_at <= ?", (utc_now(),)).rowcount

    def clear_all(self) -> int:
        with transaction() as db:
            self._ensure_table(db)
            return db.execute("DELETE FROM agent_response_cache").rowcount

    def stats(self) -> dict:
        with connect() as db:
            self._ensure_table(db)
            total = db.execute(
                "SELECT COUNT(*) AS entries, COALESCE(SUM(hit_count), 0) AS hits, "
                "COALESCE(AVG(latency_ms), 0) AS avg_origin_latency_ms FROM agent_response_cache"
            ).fetchone()
            rows = db.execute(
                "SELECT agent_type, COUNT(*) AS entries, COALESCE(SUM(hit_count), 0) AS hits "
                "FROM agent_response_cache GROUP BY agent_type ORDER BY agent_type"
            ).fetchall()
        entries = int(total["entries"] or 0)
        hits = int(total["hits"] or 0)
        total_calls = entries + hits
        return {
            "entries": entries,
            "hits": hits,
            "estimated_hit_rate": round(hits / total_calls, 4) if total_calls else 0.0,
            "avg_origin_latency_ms": round(float(total["avg_origin_latency_ms"] or 0.0), 1),
            "by_agent_type": [
                {"agent_type": r["agent_type"], "entries": int(r["entries"]), "hits": int(r["hits"])}
                for r in rows
            ],
        }


class CachedModelProvider(ModelProvider):
    """Decorator adding deterministic SQLite response caching around any ModelProvider."""

    def __init__(
        self,
        inner: ModelProvider,
        repository: CacheRepository | None = None,
        ttl_sec: int = 86400,
    ):
        self.inner = inner
        self.repository = repository or CacheRepository()
        self.ttl_sec = ttl_sec
        self.last_cache_hit = False

    def configured(self) -> bool:
        return self.inner.configured()

    def _model_label(self, agent_type: str) -> str:
        fn = getattr(self.inner, "model_name", None)
        return fn(agent_type) if callable(fn) else type(self.inner).__name__

    def make_key(self, agent_type: str, payload: dict) -> str:
        model = self._model_label(agent_type)
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(f"{agent_type}|{model}|{canonical}".encode("utf-8")).hexdigest()
        return f"{agent_type}:{digest}"

    def invoke(
        self,
        agent_type: str,
        payload: dict,
        timeout: int = 45,
        *,
        operation: AgentOperation | None = None,
    ) -> dict:
        key = self.make_key(agent_type, payload)
        cached = self.repository.get(key)
        if cached is not None:
            self.last_cache_hit = True
            from app.application.auth.service import QuotaService
            QuotaService().record_cache_hit()
            return cached
        self.last_cache_hit = False
        started = time.perf_counter()
        result = self.inner.invoke(agent_type, payload, timeout, operation=operation)
        latency_ms = int((time.perf_counter() - started) * 1000)
        self.repository.put(key, agent_type, self._model_label(agent_type), result, self.ttl_sec, latency_ms)
        return result
