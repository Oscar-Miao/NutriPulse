"""Three-layer Hierarchical Memory Architecture for NutriPulse Agent (Report 16.3).

Layer 1 - WorkingContextMemory: today's 1-second check-in, real-time weather, sensor steps,
          active scheduled training session, and daily nutrition ledger summary.
Layer 2 - ProfileConstraintMemory: structured user profile, allergies, dietary restrictions,
          injury/pain limitations, and calorie/cost safety bounds.
Layer 3 - EpisodicMemoryStore: persistent causal & preference memories learned from user
          check-ins, chat feedback, and decision card accept/dismiss history.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from app.infrastructure.context.weather import WeatherClient, WeatherSnapshot
from app.infrastructure.db.database import connect, transaction
from app.shared.errors import ApiError, require
from app.shared.util import current_user_id, as_json, new_id, today, utc_now, valid_date


ALLOWED_CHECKIN_TAGS = (
    "熬夜",
    "加班",
    "膝盖不适",
    "肩颈酸痛",
    "腰背不适",
    "身体酸痛",
    "没空做饭",
    "外出聚餐",
    "情绪低落",
    "生理期",
    "下雨",
)
INJURY_TAGS = frozenset({"膝盖不适", "肩颈酸痛", "腰背不适", "身体酸痛", "受伤", "生病"})
MEMORY_CATEGORIES = frozenset({"preference", "constraint", "feedback", "pattern"})


@dataclass(frozen=True)
class DailyCheckin:
    local_date: str
    energy_level: int  # 1=疲惫/熬夜, 2=一般, 3=充沛
    tags: tuple[str, ...] = ()
    note: str = ""
    weather: WeatherSnapshot | None = None
    updated_at: str | None = None

    @property
    def is_fatigued(self) -> bool:
        return self.energy_level == 1 or "熬夜" in self.tags or "加班" in self.tags

    @property
    def injury_tags(self) -> tuple[str, ...]:
        return tuple(tag for tag in self.tags if tag in INJURY_TAGS)

    def to_view(self) -> dict:
        return {
            "local_date": self.local_date,
            "energy_level": self.energy_level,
            "energy_label": {1: "疲惫/低电量", 2: "状态一般", 3: "精力充沛"}.get(self.energy_level, "状态一般"),
            "tags": list(self.tags),
            "note": self.note,
            "weather": self.weather.to_dict() if self.weather else None,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class EpisodicMemory:
    id: str
    category: str
    summary: str
    evidence: dict
    confidence: float
    source: str
    created_at: str

    def to_view(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class WorkingContextMemory:
    local_date: str
    checkin: DailyCheckin | None
    weather: WeatherSnapshot | None
    today_steps: int | None
    days_since_last_workout: int | None
    has_workout_history: bool
    today_scheduled_session: dict | None


@dataclass(frozen=True)
class ProfileConstraintMemory:
    allergies: tuple[str, ...]
    restrictions: tuple[str, ...]
    pain_notes: str | None
    limitations: tuple[str, ...]
    avoided_exercises: tuple[str, ...]
    max_cost_cny: float | None
    preferred_scenario: str


@dataclass(frozen=True)
class AgentContext:
    working: WorkingContextMemory
    constraints: ProfileConstraintMemory
    episodic: tuple[EpisodicMemory, ...]

    def to_prompt_dict(self) -> dict:
        return {
            "local_date": self.working.local_date,
            "checkin": self.working.checkin.to_view() if self.working.checkin else None,
            "weather": self.working.weather.to_dict() if self.working.weather else None,
            "today_steps": self.working.today_steps,
            "days_since_last_workout": self.working.days_since_last_workout,
            "today_scheduled_session": self.working.today_scheduled_session,
            "constraints": {
                "allergies": list(self.constraints.allergies),
                "restrictions": list(self.constraints.restrictions),
                "pain_notes": self.constraints.pain_notes,
                "limitations": list(self.constraints.limitations),
                "avoided_exercises": list(self.constraints.avoided_exercises),
                "max_cost_cny": self.constraints.max_cost_cny,
                "preferred_scenario": self.constraints.preferred_scenario,
            },
            "recent_memories": [
                {"category": m.category, "summary": m.summary, "confidence": m.confidence}
                for m in self.episodic[:8]
            ],
        }


class DailyCheckinRepository:
    """SQLite persistence for Layer-1 daily check-ins."""

    def _ensure_table(self, db: sqlite3.Connection) -> None:
        db.execute(
            """CREATE TABLE IF NOT EXISTS daily_checkins (
                user_id TEXT NOT NULL,
                local_date TEXT NOT NULL,
                energy_level INTEGER NOT NULL CHECK(energy_level IN (1, 2, 3)),
                tags_json TEXT NOT NULL DEFAULT '[]',
                note TEXT NOT NULL DEFAULT '',
                weather_json TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, local_date)
            )"""
        )

    def get(self, day: str, user_id: str | None = None) -> DailyCheckin | None:
        uid = user_id or current_user_id()
        with connect() as db:
            self._ensure_table(db)
            row = db.execute(
                "SELECT * FROM daily_checkins WHERE user_id=? AND local_date=?",
                (uid, day),
            ).fetchone()
        if row is None:
            return None
        weather_raw = json.loads(row["weather_json"]) if row["weather_json"] else None
        return DailyCheckin(
            local_date=row["local_date"],
            energy_level=int(row["energy_level"]),
            tags=tuple(json.loads(row["tags_json"] or "[]")),
            note=str(row["note"] or ""),
            weather=WeatherSnapshot.from_dict(weather_raw),
            updated_at=row["updated_at"],
        )

    def upsert(self, checkin: DailyCheckin, user_id: str | None = None) -> DailyCheckin:
        uid = user_id or current_user_id()
        stamp = utc_now()
        with transaction() as db:
            self._ensure_table(db)
            db.execute(
                """INSERT INTO daily_checkins(
                    user_id, local_date, energy_level, tags_json, note, weather_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, local_date) DO UPDATE SET
                    energy_level=excluded.energy_level,
                    tags_json=excluded.tags_json,
                    note=excluded.note,
                    weather_json=COALESCE(excluded.weather_json, daily_checkins.weather_json),
                    updated_at=excluded.updated_at""",
                (
                    uid,
                    checkin.local_date,
                    checkin.energy_level,
                    as_json(list(checkin.tags)),
                    checkin.note,
                    as_json(checkin.weather.to_dict()) if checkin.weather else None,
                    stamp,
                    stamp,
                ),
            )
        return DailyCheckin(
            local_date=checkin.local_date,
            energy_level=checkin.energy_level,
            tags=checkin.tags,
            note=checkin.note,
            weather=checkin.weather,
            updated_at=stamp,
        )


class EpisodicMemoryStore:
    """SQLite persistence for Layer-3 long-term causal & preference memories."""

    def _ensure_table(self, db: sqlite3.Connection) -> None:
        db.execute(
            """CREATE TABLE IF NOT EXISTS agent_memories (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                category TEXT NOT NULL CHECK(category IN ('preference', 'constraint', 'feedback', 'pattern')),
                summary TEXT NOT NULL,
                evidence_json TEXT NOT NULL DEFAULT '{}',
                confidence REAL NOT NULL DEFAULT 0.8,
                source TEXT NOT NULL DEFAULT 'agent',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                expires_at TEXT
            )"""
        )

    def record(
        self,
        category: str,
        summary: str,
        evidence: dict | None = None,
        confidence: float = 0.8,
        source: str = "agent",
        user_id: str | None = None,
    ) -> EpisodicMemory:
        uid = user_id or current_user_id()
        require(category in MEMORY_CATEGORIES, "记忆类别无效")
        clean_summary = str(summary or "").strip()
        require(1 <= len(clean_summary) <= 240, "记忆摘要需在 1-240 字之间")
        conf = round(max(0.0, min(1.0, float(confidence))), 2)
        stamp = utc_now()
        with transaction() as db:
            self._ensure_table(db)
            existing = db.execute(
                "SELECT id, created_at FROM agent_memories WHERE user_id=? AND category=? AND summary=? LIMIT 1",
                (uid, category, clean_summary),
            ).fetchone()
            if existing is not None:
                db.execute(
                    "UPDATE agent_memories SET evidence_json=?, confidence=?, source=?, created_at=? WHERE id=?",
                    (as_json(evidence or {}), conf, source, stamp, existing["id"]),
                )
                return EpisodicMemory(
                    id=existing["id"],
                    category=category,
                    summary=clean_summary,
                    evidence=evidence or {},
                    confidence=conf,
                    source=source,
                    created_at=stamp,
                )
            ident = new_id()
            db.execute(
                """INSERT INTO agent_memories(
                    id, user_id, category, summary, evidence_json, confidence, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (ident, uid, category, clean_summary, as_json(evidence or {}), conf, source, stamp),
            )
            return EpisodicMemory(
                id=ident,
                category=category,
                summary=clean_summary,
                evidence=evidence or {},
                confidence=conf,
                source=source,
                created_at=stamp,
            )

    def list_recent(self, limit: int = 20, user_id: str | None = None) -> list[EpisodicMemory]:
        uid = user_id or current_user_id()
        safe_limit = max(1, min(100, int(limit)))
        with connect() as db:
            self._ensure_table(db)
            rows = db.execute(
                """SELECT * FROM agent_memories
                   WHERE user_id=? AND (expires_at IS NULL OR expires_at > ?)
                   ORDER BY created_at DESC, rowid DESC LIMIT ?""",
                (uid, utc_now(), safe_limit),
            ).fetchall()
        return [
            EpisodicMemory(
                id=r["id"],
                category=r["category"],
                summary=r["summary"],
                evidence=json.loads(r["evidence_json"] or "{}"),
                confidence=float(r["confidence"]),
                source=r["source"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def delete(self, memory_id: str, user_id: str | None = None) -> dict:
        uid = user_id or current_user_id()
        with transaction() as db:
            self._ensure_table(db)
            deleted = db.execute(
                "DELETE FROM agent_memories WHERE id=? AND user_id=?",
                (memory_id, uid),
            ).rowcount
            if deleted == 0:
                raise ApiError("NOT_FOUND", "记忆条目不存在", 404)
        return {"deleted": True, "id": memory_id}

    def count(self, user_id: str | None = None) -> int:
        uid = user_id or current_user_id()
        with connect() as db:
            self._ensure_table(db)
            row = db.execute("SELECT COUNT(*) AS n FROM agent_memories WHERE user_id=?", (uid,)).fetchone()
        return int(row["n"] or 0)


class MemoryManager:
    """Facade managing all three memory layers and 1-second check-in ingestion."""

    def __init__(
        self,
        checkins: DailyCheckinRepository | None = None,
        episodic: EpisodicMemoryStore | None = None,
        weather_client: WeatherClient | None = None,
    ):
        self.checkins = checkins or DailyCheckinRepository()
        self.episodic = episodic or EpisodicMemoryStore()
        self.weather_client = weather_client or WeatherClient()

    def submit_checkin(self, data: dict, day: str | None = None) -> dict:
        target_day = valid_date(day or data.get("local_date") or today())
        energy = data.get("energy_level")
        require(type(energy) is int and energy in (1, 2, 3), "精力等级必须为 1（疲惫）、2（一般）或 3（充沛）")
        raw_tags = data.get("tags") or []
        require(isinstance(raw_tags, list) and len(raw_tags) <= 8, "状态标签数量无效")
        tags = tuple(dict.fromkeys(str(t).strip() for t in raw_tags if isinstance(t, str) and 1 <= len(t.strip()) <= 20))
        note = str(data.get("note") or "").strip()
        require(len(note) <= 200, "状态备注不能超过 200 字")

        weather = WeatherSnapshot.from_dict(data.get("weather"))
        if weather is None and data.get("fetch_weather", True):
            weather = self.weather_client.current(
                lat=data.get("lat"),
                lon=data.get("lon"),
                city=data.get("city"),
            )

        saved = self.checkins.upsert(
            DailyCheckin(local_date=target_day, energy_level=energy, tags=tags, note=note, weather=weather)
        )
        # Automatically distill high-signal discomfort/constraint tags into Layer-3 episodic memory.
        for tag in saved.injury_tags:
            self.episodic.record(
                category="constraint",
                summary=f"近期反馈「{tag}」，需避免高冲击动作并优先安排恢复拉伸",
                evidence={"local_date": target_day, "tag": tag, "note": note},
                confidence=0.9,
                source="checkin",
            )
        if energy == 1 and ("熬夜" in tags or "加班" in tags):
            self.episodic.record(
                category="pattern",
                summary="在熬夜或加班导致低精力日，优先采取弹性止损与恢复方案以防断签",
                evidence={"local_date": target_day, "tags": list(tags)},
                confidence=0.82,
                source="checkin",
            )
        return saved.to_view()

    def get_checkin(self, day: str | None = None) -> dict | None:
        item = self.checkins.get(valid_date(day or today()))
        return item.to_view() if item else None

    def _today_scheduled_session(self, day: str) -> dict | None:
        with connect() as db:
            row = db.execute(
                """SELECT s.id, s.enrollment_id, s.scheduled_date, s.title, s.template_json,
                          s.overrides_json, s.status, p.name AS plan_name
                   FROM plan_session_instances s
                   JOIN user_plan_enrollments e ON e.id = s.enrollment_id
                   JOIN training_plans p ON p.id = e.plan_id
                   WHERE e.user_id=? AND e.status='ACTIVE' AND s.scheduled_date=? AND s.status='SCHEDULED'
                   LIMIT 1""",
                (current_user_id(), day),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "enrollment_id": row["enrollment_id"],
            "scheduled_date": row["scheduled_date"],
            "title": row["title"],
            "plan_name": row["plan_name"],
            "exercises": json.loads(row["template_json"] or "[]"),
            "overrides": json.loads(row["overrides_json"] or "[]"),
            "status": row["status"],
        }

    def _workout_inactivity(self, day: str) -> tuple[int | None, bool]:
        with connect() as db:
            row = db.execute(
                "SELECT MAX(local_date) AS last_day, COUNT(*) AS cnt FROM workout_sessions WHERE user_id=? AND local_date <= ?",
                (current_user_id(), day),
            ).fetchone()
        cnt = int(row["cnt"] or 0)
        if cnt == 0 or not row["last_day"]:
            return None, False
        delta = (date.fromisoformat(day) - date.fromisoformat(row["last_day"])).days
        return max(0, delta), True

    def build_context(self, day: str, profile_state: dict, day_state: dict) -> AgentContext:
        checkin = self.checkins.get(day)
        weather = checkin.weather if (checkin and checkin.weather) else None
        steps_raw = day_state.get("steps")
        today_steps = int(steps_raw) if steps_raw is not None else None
        days_since, has_history = self._workout_inactivity(day)
        scheduled = self._today_scheduled_session(day)

        training = profile_state.get("training") or {}
        dining = profile_state.get("dining") or {}
        working = WorkingContextMemory(
            local_date=day,
            checkin=checkin,
            weather=weather,
            today_steps=today_steps,
            days_since_last_workout=days_since,
            has_workout_history=has_history,
            today_scheduled_session=scheduled,
        )
        constraints = ProfileConstraintMemory(
            allergies=tuple(profile_state.get("allergies") or ()),
            restrictions=tuple(profile_state.get("restrictions") or ()),
            pain_notes=training.get("pain_notes"),
            limitations=tuple(training.get("limitations") or ()),
            avoided_exercises=tuple(training.get("avoided_exercises") or ()),
            max_cost_cny=dining.get("max_cost_cny"),
            preferred_scenario=str(dining.get("preferred_scenario") or "any"),
        )
        memories = tuple(self.episodic.list_recent(limit=12))
        return AgentContext(working=working, constraints=constraints, episodic=memories)
