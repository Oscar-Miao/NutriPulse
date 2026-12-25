"""今日决策卡：多源感知（三层记忆 + 传感器 + 天气）→ 规则/多智能体决策（R1-R5）→ 采纳执行 → 回读验证。

面向对象结构（报告第 7 & 16 章）：
- `DecisionCardService`：应用服务，编排完整"感知-决策-安全校验-执行-回读-记忆沉淀"闭环；
  所有依赖通过构造函数注入（仓储 / 餐食门面 / 规则集 / 三层记忆 / 编排器），完全可替换与单测。
- `DecisionCardRepository`：封装 SQLite，返回不可变 `DecisionCard` 实体。
- `DecisionRule` 策略族（R1-R5）：确定性规则，遵循开闭原则。
- `AgentOrchestrator`：记录 Perception → Planner → SafetyCritic 轨迹并可选由大模型润色文案。
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from app.agent.memory import MemoryManager
from app.agent.orchestrator import AgentOrchestrator
from app.agent.trace import TraceRepository
from app.application.agent import decision_rules
from app.application.analytics.service import day_summary
from app.application.fitness import service as fitness_service
from app.application.nutrition.nutrition_service import NutritionService
from app.application.profile.service import (
    check_dietary_constraints,
    check_nutrition_eligibility,
    get_profile,
)
from app.application.recommendation.service import (
    _candidate_rows,
    _ingredient_nutrition,
    _violates_ingredients,
    _within_energy_budget,
)
from app.domain.entities import DecisionCard, MealEntry
from app.infrastructure.db.database import connect, transaction
from app.infrastructure.db.decision_card_repository import DecisionCardRepository
from app.shared.errors import ApiError, require
from app.shared.util import current_user_id, as_json, json_value, new_id, today, utc_now, valid_date

MEAL_ORDER = ("breakfast", "lunch", "dinner", "snack")
TRIGGERS = ("page_open", "workout_saved", "checkin_saved", "sensor_synced", "manual")


def safe_candidates(profile: dict, state: dict) -> list[dict]:
    """与推荐相同的安全候选池：场景、价格、时长、过敏/忌口、预算全部满足才入池。"""
    excluded = {str(x).lower() for x in profile["allergies"] + profile["restrictions"]}
    dining = profile["dining"]
    max_cost = dining["max_cost_cny"]
    remaining = float(state["energy"]["remaining_kcal"]) if state["has_target"] else None
    result = []
    for recipe in _candidate_rows():
        if dining["preferred_scenario"] != "any" and recipe["scenario"] != dining["preferred_scenario"]:
            continue
        cost = recipe["estimated_cost_cny"]
        if max_cost is not None and (cost is None or cost > max_cost):
            continue
        if (
            recipe["scenario"] == "self_cook"
            and dining["max_cook_minutes"] is not None
            and recipe["prep_minutes"] + recipe["cook_minutes"] > dining["max_cook_minutes"]
        ):
            continue
        if excluded & {str(x).lower() for x in json_value(recipe["allergens_json"], [])}:
            continue
        if _violates_ingredients(recipe["ingredients"], excluded):
            continue
        nutrition_info = _ingredient_nutrition(recipe["ingredients"])
        if remaining is not None and not _within_energy_budget(nutrition_info["kcal"], remaining):
            continue
        result.append(
            {
                "recipe_id": recipe["id"],
                "name": recipe["name"],
                "kcal": nutrition_info["kcal"],
                "protein_g": nutrition_info["protein_g"],
                "carb_g": nutrition_info["carb_g"],
                "fat_g": nutrition_info["fat_g"],
            }
        )
    return result


class DecisionCardService:
    def __init__(
        self,
        repository: DecisionCardRepository | None = None,
        nutrition_service: NutritionService | None = None,
        profile_provider=get_profile,
        summary_provider=day_summary,
        candidate_provider=safe_candidates,
        rules: tuple[decision_rules.DecisionRule, ...] = decision_rules.RULES,
        clock=utc_now,
        memory_manager: MemoryManager | None = None,
        orchestrator: AgentOrchestrator | None = None,
        trace_repository: TraceRepository | None = None,
    ):
        self.repository = repository or DecisionCardRepository()
        self.nutrition = nutrition_service or NutritionService()
        self.profile_provider = profile_provider
        self.summary_provider = summary_provider
        self.candidate_provider = candidate_provider
        self.rules = tuple(rules)
        self.clock = clock
        self.memory = memory_manager or MemoryManager()
        self.traces = trace_repository or TraceRepository()
        self.orchestrator = orchestrator or AgentOrchestrator(
            memory_manager=self.memory,
            trace_repository=self.traces,
        )

    # ---------- 感知 ----------

    def _recent_counts(self, day: str) -> dict[str, int]:
        """近 7 天（含当天）按菜谱统计计划/已吃次数。"""
        with connect() as db:
            rows = db.execute(
                """
                SELECT i.candidate_ref_id AS recipe_id, COUNT(*) AS n
                FROM meals m JOIN recommendation_items i ON i.id = m.source_ref_id
                WHERE m.user_id=? AND m.local_date BETWEEN date(?, '-6 days') AND ?
                  AND m.status IN ('PLANNED','CONSUMED') AND m.deleted_at IS NULL
                  AND m.source_type='recommendation'
                GROUP BY i.candidate_ref_id""",
                (current_user_id(), day, day),
            ).fetchall()
        return {row["recipe_id"]: int(row["n"]) for row in rows}

    def _planned_meals(self, day: str) -> list[MealEntry]:
        result = []
        for meal in self.nutrition.list_meals(day):
            if meal["status"] != "PLANNED":
                continue
            recipe_id = self.repository.recipe_id_for(meal.get("source_type"), meal.get("source_ref_id"))
            result.append(MealEntry.from_api(meal, recipe_id))
        return result

    @staticmethod
    def _next_meal_type(meals: list[dict]) -> str:
        consumed = {meal["meal_type"] for meal in meals if meal["status"] == "CONSUMED"}
        for kind in MEAL_ORDER:
            if kind not in consumed:
                return kind
        return "snack"

    def _context(self, day: str, state: dict, profile: dict, agent_ctx) -> dict:
        meals = self.nutrition.list_meals(day)
        planned = self._planned_meals(day)
        return {
            "has_target": bool(state["has_target"]),
            "target": state.get("target") or {},
            "intake_kcal": float(state["energy"]["intake_kcal"]),
            "remaining_kcal": float(state["energy"]["remaining_kcal"]),
            "protein_g": float(state["macros"]["protein_g"]),
            "carb_g": float(state["macros"]["carb_g"]),
            "fat_g": float(state["macros"]["fat_g"]),
            "water_ml": float(state["water_ml"]),
            "strength_kcal": float(state["strength_kcal"]),
            "workout_minutes": float(state["workout_minutes"]),
            "training_volume": float(state["training_volume"]),
            "planned": [
                {
                    "id": entry.id,
                    "meal_type": entry.meal_type,
                    "title": entry.title,
                    "kcal": entry.total_kcal,
                    "recipe_id": entry.recipe_id,
                }
                for entry in planned
            ],
            "recent": self._recent_counts(day),
            "candidates": self.candidate_provider(profile, state),
            "next_meal_type": self._next_meal_type(meals),
            # Layer-1 working memory fields for R4 (ElasticRecovery) & R5 (MicroActivation)
            "checkin": agent_ctx.working.checkin.to_view() if agent_ctx.working.checkin else None,
            "weather": agent_ctx.working.weather.to_dict() if agent_ctx.working.weather else None,
            "today_steps": agent_ctx.working.today_steps,
            "days_since_last_workout": agent_ctx.working.days_since_last_workout,
            "has_workout_history": agent_ctx.working.has_workout_history,
            "today_scheduled_session": agent_ctx.working.today_scheduled_session,
        }

    # ---------- 决策 ----------

    def _attach_trace(self, view: dict, trace: dict | None = None) -> dict:
        resolved = trace or self.traces.latest_for_ref(view["id"])
        if resolved is not None:
            view["trace"] = resolved
        return view

    def today_card(
        self,
        trigger: str = "page_open",
        day: str | None = None,
        *,
        polish: bool = False,
        refresh_pending: bool = False,
    ) -> dict | None:
        """取今天待处理的决策卡；没有则按三层记忆 + 规则 R1-R5 生成一张（当天最多 MAX_CARDS_PER_DAY 张）。"""
        day = valid_date(day or today())
        require(trigger in TRIGGERS, "触发来源无效")
        if day != today():
            return None
        profile = self.profile_provider()
        try:
            check_nutrition_eligibility(profile)
            check_dietary_constraints(profile)
        except ApiError:
            return None
        state = self.summary_provider(day)
        if not state["has_target"]:
            return None
        if refresh_pending:
            self.repository.delete_pending_for(current_user_id(), day)
        existing = self.repository.pending_for(current_user_id(), day)
        if existing is not None:
            return self._attach_trace(existing.to_view())
        shown = self.repository.rule_ids_for(current_user_id(), day)
        if len(shown) >= decision_rules.MAX_CARDS_PER_DAY:
            return None
        shown_set = set(shown)
        agent_ctx = self.memory.build_context(day, profile, state)
        ctx = self._context(day, state, profile, agent_ctx)
        draft = None
        for rule in self.rules:
            if rule.rule_id in shown_set:
                continue
            draft = rule.evaluate(ctx)
            if draft is not None:
                break
        if draft is None:
            return None

        card_id = new_id()
        audited_draft, trace_view = self.orchestrator.audit_decision_card(
            card_id=card_id,
            draft=draft,
            agent_context=agent_ctx,
            allow_polish=polish,
        )
        card = DecisionCard(
            id=card_id,
            local_date=day,
            trigger=trigger,
            rule_id=audited_draft["rule_id"],
            status=DecisionCard.PENDING,
            action=audited_draft["action"],
            title=audited_draft["title"],
            reason=audited_draft["reason"],
            params=audited_draft["params"],
            alternatives=tuple(audited_draft["alternatives"]),
            evidence=tuple(audited_draft["evidence"]),
            created_at=self.clock(),
        )
        self.repository.add(card)
        return self._attach_trace(card.to_view(), trace_view)

    # ---------- 执行 + 回读 ----------

    def _plan_from_recipe(
        self,
        recipe_id: str,
        meal_type: str,
        day: str,
        card_id: str,
        servings: float = 1.0,
    ) -> dict:
        with connect() as db:
            recipe = db.execute("SELECT * FROM recipes WHERE id=?", (recipe_id,)).fetchone()
            if recipe is None:
                raise ApiError("NOT_FOUND", "菜谱不存在", 404)
            ingredients = [
                dict(row)
                for row in db.execute(
                    """SELECT f.*,ri.grams FROM recipe_ingredients ri
                       JOIN food_items f ON f.id=ri.food_id WHERE ri.recipe_id=? ORDER BY ri.rowid""",
                    (recipe_id,),
                )
            ]
        items = []
        for food in ingredients:
            grams = round(float(food["grams"]) * servings, 1)
            items.append(
                {
                    "food_id": food["id"],
                    "display_name": food["name"],
                    "amount": grams,
                    "unit": "g",
                    "grams": grams,
                    "kcal": round(float(food["kcal"]) * grams / 100, 1),
                    "carb_g": round(float(food["carb_g"]) * grams / 100, 1),
                    "protein_g": round(float(food["protein_g"]) * grams / 100, 1),
                    "fat_g": round(float(food["fat_g"]) * grams / 100, 1),
                    "fiber_g": round(float(food["fiber_g"]) * grams / 100, 1),
                }
            )
        return self.nutrition.create_meal(
            {
                "local_date": day,
                "meal_type": meal_type,
                "status": "PLANNED",
                "source_type": "decision_card",
                "source_ref_id": card_id,
                "note": f"{recipe['name']} ×{servings:g}",
                "items": items,
            },
            f"decision-{card_id}",
        )

    def _reschedule_session(self, card: DecisionCard, day: str) -> tuple[str, dict]:
        session_id = card.params.get("session_id")
        with transaction() as db:
            row = db.execute(
                """SELECT s.*, e.user_id FROM plan_session_instances s
                   JOIN user_plan_enrollments e ON e.id = s.enrollment_id
                   WHERE s.id=? AND e.user_id=?""",
                (session_id, current_user_id()),
            ).fetchone()
            if row is None or row["status"] != "SCHEDULED" or row["scheduled_date"] != day:
                self._expire(card, "CARD_STALE", "今日训练排程已变化，这条建议不再适用")
            existing_dates = {
                r["scheduled_date"]
                for r in db.execute(
                    "SELECT scheduled_date FROM plan_session_instances WHERE enrollment_id=?",
                    (row["enrollment_id"],),
                )
            }
            base = date.fromisoformat(day)
            target_date = None
            for delta in (1, 2, 3):
                candidate = (base + timedelta(days=delta)).isoformat()
                if candidate not in existing_dates:
                    target_date = candidate
                    break

            overrides = json.loads(row["overrides_json"] or "[]")
            if target_date is not None:
                overrides.append(
                    {
                        "type": "elastic_reschedule",
                        "from_date": day,
                        "to_date": target_date,
                        "reason": "弹性止损顺延（决策卡 R4）",
                        "at": self.clock(),
                    }
                )
                db.execute(
                    "UPDATE plan_session_instances SET scheduled_date=?, overrides_json=? WHERE id=?",
                    (target_date, as_json(overrides), session_id),
                )
                applied_ref = f"{session_id}@{target_date}"
                extra = {"rescheduled_to": target_date, "mode": "shifted"}
            else:
                overrides.append(
                    {
                        "index": 0,
                        "replacement": "10 分钟肩颈与全身低冲击恢复拉伸",
                        "reason": "弹性止损降级（决策卡 R4）",
                        "at": self.clock(),
                    }
                )
                db.execute(
                    "UPDATE plan_session_instances SET title=?, overrides_json=? WHERE id=?",
                    ("弹性恢复拉伸（已降级）", as_json(overrides), session_id),
                )
                applied_ref = f"{session_id}@recovery"
                extra = {"rescheduled_to": day, "mode": "downgraded_recovery"}
        self.memory.episodic.record(
            category="feedback",
            summary="用户采纳了弹性止损建议（顺延高强度训练或切换恢复拉伸），重视反断签保护",
            evidence={"card_id": card.id, "local_date": day, **extra},
            confidence=0.88,
            source="decision_card",
        )
        return applied_ref, extra

    def _run_micro_activation(self, card: DecisionCard, day: str) -> tuple[str, dict]:
        workout_type = card.params.get("workout_type") or "walking"
        minutes = int(card.params.get("minutes") or 10)
        label = str(card.params.get("label") or "10 分钟轻松微激活")
        workout = fitness_service.create_workout(
            {
                "version": fitness_service.workout_context()["version"],
                "local_date": day,
                "workout_type": workout_type,
                "intensity": "low",
                "minutes": minutes,
                "kcal": round(minutes * 3.0, 1),
            },
            f"decision-{card.id}",
        )
        self.memory.episodic.record(
            category="feedback",
            summary=f"用户在低活跃日采纳了「{label}」微激活建议，低摩擦行动有效",
            evidence={"card_id": card.id, "workout_id": workout["id"], "minutes": minutes},
            confidence=0.85,
            source="decision_card",
        )
        return workout["id"], {"workout_id": workout["id"], "minutes": minutes}

    def _expire(self, card: DecisionCard, code: str, message: str) -> None:
        self.repository.update(card.closed(DecisionCard.EXPIRED, self.clock()))
        raise ApiError(code, message, 409)

    def accept(self, card_id: str, data: dict | None = None) -> dict:
        """采纳：调用业务接口改计划 → 回读账本验证 → 沉淀记忆 → 标记 ACCEPTED。重复采纳幂等返回。"""
        data = data or {}
        card = self.repository.get(current_user_id(), card_id)
        if card is None:
            raise ApiError("NOT_FOUND", "决策卡不存在", 404)
        if card.status == DecisionCard.ACCEPTED:
            return self._attach_trace(card.to_view())
        if not card.is_pending:
            raise ApiError("CARD_CLOSED", "该建议已失效或已忽略", 409)
        day = card.local_date
        profile = self.profile_provider()
        check_nutrition_eligibility(profile)
        check_dietary_constraints(profile)
        state = self.summary_provider(day)
        extra_verify: dict = {}

        if card.action == "remove_planned":
            entries = {
                entry.id: entry
                for entry in (MealEntry.from_api(meal) for meal in self.nutrition.list_meals(day))
            }
            meal = entries.get(card.params.get("meal_id"))
            if meal is None or not meal.is_planned:
                self._expire(card, "CARD_STALE", "计划餐已变化，这条建议不再适用")
            self.nutrition.delete_meal(meal.id, {"version": meal.version})
            applied_ref = meal.id
        elif card.action == "plan_meal":
            recipe_id = data.get("recipe_id") or card.params.get("recipe_id")
            require(isinstance(recipe_id, str) and card.allows_recipe(recipe_id), "菜谱不在本卡候选内")
            safe = {c["recipe_id"]: c for c in self.candidate_provider(profile, state)}
            if recipe_id not in safe:
                self._expire(card, "HARD_CONSTRAINT_VIOLATION", "该菜谱已不符合当前预算或饮食限制")
            meal_type = card.params.get("meal_type") or "dinner"
            require(meal_type in MEAL_ORDER, "餐别无效")
            replace_id = card.params.get("replace_meal_id")
            if replace_id:
                entries = {
                    entry.id: entry
                    for entry in (MealEntry.from_api(meal) for meal in self.nutrition.list_meals(day))
                }
                old = entries.get(replace_id)
                if old is not None and old.is_planned:
                    self.nutrition.delete_meal(old.id, {"version": old.version})
            meal = self._plan_from_recipe(
                recipe_id, meal_type, day, card.id, float(card.params.get("servings") or 1)
            )
            applied_ref = meal["id"]
        elif card.action == "reschedule_session":
            applied_ref, extra_verify = self._reschedule_session(card, day)
        elif card.action == "micro_activation":
            applied_ref, extra_verify = self._run_micro_activation(card, day)
        else:
            raise ApiError("CARD_INVALID", "决策卡动作无效", 500)

        verify = self.summary_provider(day)
        remaining = round(float(verify["energy"]["remaining_kcal"]), 1)
        accepted = card.accepted(applied_ref, self.clock())
        self.repository.update(accepted)
        view = self._attach_trace(accepted.to_view())
        view["applied"] = applied_ref
        view["verification"] = {
            "remaining_kcal": remaining,
            "within_budget": remaining >= 0,
            "protein_g": round(float(verify["macros"]["protein_g"]), 1),
            "planned_meals": len(self._planned_meals(day)),
            "workout_minutes": round(float(verify.get("workout_minutes") or 0), 1),
            "ok": True if card.action in ("reschedule_session", "micro_activation") else remaining >= 0,
            **extra_verify,
        }
        return view

    def dismiss(self, card_id: str) -> dict:
        card = self.repository.get(current_user_id(), card_id)
        if card is None:
            raise ApiError("NOT_FOUND", "决策卡不存在", 404)
        if card.is_pending:
            card = card.closed(DecisionCard.DISMISSED, self.clock())
            self.repository.update(card)
            self.memory.episodic.record(
                category="feedback",
                summary=f"用户忽略了规则 {card.rule_id}（{card.action}）的主动建议，后续需降低同类打扰频率",
                evidence={"card_id": card.id, "rule_id": card.rule_id, "action": card.action},
                confidence=0.72,
                source="decision_card",
            )
        return self._attach_trace(card.to_view())


_default_service: DecisionCardService | None = None


def _service() -> DecisionCardService:
    global _default_service
    if _default_service is None:
        _default_service = DecisionCardService()
    return _default_service


def today_card(trigger: str = "page_open", day: str | None = None, *, polish: bool = False) -> dict | None:
    return _service().today_card(trigger, day, polish=polish)


def accept(card_id: str, data: dict | None = None) -> dict:
    return _service().accept(card_id, data)


def dismiss(card_id: str) -> dict:
    return _service().dismiss(card_id)
