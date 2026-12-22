"""今日决策卡：Agent 主动发现（规则）→ 出卡 → 采纳后调工具改计划 → 回读账本验证。

面向对象结构（报告第 7 章）：
- `DecisionCardService`：应用服务，编排一次"感知-决策-执行-回读"；
  依赖通过构造函数注入（仓储 / 餐食服务 / 规则集 / 画像与汇总提供者），便于替换与单测。
- `DecisionCardRepository`：封装 SQLite，返回 `DecisionCard` 实体。
- `DecisionRule` 实现类（decision_rules.py）：确定性规则，可插拔。
- `NutritionService`：既有餐食用例的门面。

与推荐/对话的关系：推荐要用户点"生成"、对话要用户先开口；决策卡由服务端在
进入页面或保存训练后主动评估，每天最多 MAX_CARDS_PER_DAY 张，同类规则当天不重复。
"""
from __future__ import annotations

from app.application.agent import decision_rules
from app.application.analytics.service import day_summary
from app.application.nutrition.nutrition_service import NutritionService
from app.application.profile.service import (check_dietary_constraints, check_nutrition_eligibility,
                                             get_profile)
from app.application.recommendation.service import (_candidate_rows, _ingredient_nutrition,
                                                    _violates_ingredients, _within_energy_budget)
from app.domain.entities import DecisionCard, MealEntry
from app.infrastructure.db.decision_card_repository import DecisionCardRepository
from app.infrastructure.db.database import connect
from app.shared.errors import ApiError, require
from app.shared.util import USER_ID, json_value, new_id, today, utc_now, valid_date

MEAL_ORDER = ("breakfast", "lunch", "dinner", "snack")
TRIGGERS = ("page_open", "workout_saved", "manual")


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
        if recipe["scenario"] == "self_cook" and dining["max_cook_minutes"] is not None and \
                recipe["prep_minutes"] + recipe["cook_minutes"] > dining["max_cook_minutes"]:
            continue
        if excluded & {str(x).lower() for x in json_value(recipe["allergens_json"], [])}:
            continue
        if _violates_ingredients(recipe["ingredients"], excluded):
            continue
        nutrition_info = _ingredient_nutrition(recipe["ingredients"])
        if remaining is not None and not _within_energy_budget(nutrition_info["kcal"], remaining):
            continue
        result.append({"recipe_id": recipe["id"], "name": recipe["name"],
                       "kcal": nutrition_info["kcal"], "protein_g": nutrition_info["protein_g"],
                       "carb_g": nutrition_info["carb_g"], "fat_g": nutrition_info["fat_g"]})
    return result


class DecisionCardService:
    def __init__(self, repository: DecisionCardRepository | None = None,
                 nutrition_service: NutritionService | None = None,
                 profile_provider=get_profile, summary_provider=day_summary,
                 candidate_provider=safe_candidates,
                 rules: tuple[decision_rules.DecisionRule, ...] = decision_rules.RULES,
                 clock=utc_now):
        self.repository = repository or DecisionCardRepository()
        self.nutrition = nutrition_service or NutritionService()
        self.profile_provider = profile_provider
        self.summary_provider = summary_provider
        self.candidate_provider = candidate_provider
        self.rules = tuple(rules)
        self.clock = clock

    # ---------- 感知 ----------

    def _recent_counts(self, day: str) -> dict[str, int]:
        """近 7 天（含当天）按菜谱统计计划/已吃次数。"""
        with connect() as db:
            rows = db.execute("""
                SELECT i.candidate_ref_id AS recipe_id, COUNT(*) AS n
                FROM meals m JOIN recommendation_items i ON i.id = m.source_ref_id
                WHERE m.user_id=? AND m.local_date BETWEEN date(?, '-6 days') AND ?
                  AND m.status IN ('PLANNED','CONSUMED') AND m.deleted_at IS NULL
                  AND m.source_type='recommendation'
                GROUP BY i.candidate_ref_id""", (USER_ID, day, day)).fetchall()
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

    def _context(self, day: str, state: dict, profile: dict) -> dict:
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
            "planned": [{"id": entry.id, "meal_type": entry.meal_type, "title": entry.title,
                         "kcal": entry.total_kcal, "recipe_id": entry.recipe_id} for entry in planned],
            "recent": self._recent_counts(day),
            "candidates": self.candidate_provider(profile, state),
            "next_meal_type": self._next_meal_type(meals),
        }

    # ---------- 决策 ----------

    def today_card(self, trigger: str = "page_open", day: str | None = None) -> dict | None:
        """取今天待处理的决策卡；没有则按规则生成一张（当天最多 MAX_CARDS_PER_DAY 张）。"""
        day = valid_date(day or today())
        require(trigger in TRIGGERS, "触发来源无效")
        if day != today():
            return None
        profile = self.profile_provider()
        try:
            check_nutrition_eligibility(profile)
            check_dietary_constraints(profile)
        except ApiError:
            # 未确认适用范围或饮食限制待复核时不生成任何主动建议。
            return None
        state = self.summary_provider(day)
        if not state["has_target"]:
            return None
        existing = self.repository.pending_for(USER_ID, day)
        if existing is not None:
            return existing.to_view()
        shown = self.repository.rule_ids_for(USER_ID, day)
        if len(shown) >= decision_rules.MAX_CARDS_PER_DAY:
            return None
        shown_set = set(shown)
        ctx = self._context(day, state, profile)
        draft = None
        for rule in self.rules:
            if rule.rule_id in shown_set:
                continue
            draft = rule.evaluate(ctx)
            if draft is not None:
                break
        if draft is None:
            return None
        card = DecisionCard(
            id=new_id(), local_date=day, trigger=trigger, rule_id=draft["rule_id"],
            status=DecisionCard.PENDING, action=draft["action"], title=draft["title"],
            reason=draft["reason"], params=draft["params"],
            alternatives=tuple(draft["alternatives"]), evidence=tuple(draft["evidence"]),
            created_at=self.clock(),
        )
        self.repository.add(card)
        return card.to_view()

    # ---------- 执行 + 回读 ----------

    def _plan_from_recipe(self, recipe_id: str, meal_type: str, day: str, card_id: str,
                          servings: float = 1.0) -> dict:
        with connect() as db:
            recipe = db.execute("SELECT * FROM recipes WHERE id=?", (recipe_id,)).fetchone()
            if recipe is None:
                raise ApiError("NOT_FOUND", "菜谱不存在", 404)
            ingredients = [dict(row) for row in db.execute("""SELECT f.*,ri.grams FROM recipe_ingredients ri
                JOIN food_items f ON f.id=ri.food_id WHERE ri.recipe_id=? ORDER BY ri.rowid""", (recipe_id,))]
        items = []
        for food in ingredients:
            grams = round(float(food["grams"]) * servings, 1)
            items.append({
                "food_id": food["id"], "display_name": food["name"], "amount": grams, "unit": "g",
                "grams": grams,
                "kcal": round(float(food["kcal"]) * grams / 100, 1),
                "carb_g": round(float(food["carb_g"]) * grams / 100, 1),
                "protein_g": round(float(food["protein_g"]) * grams / 100, 1),
                "fat_g": round(float(food["fat_g"]) * grams / 100, 1),
                "fiber_g": round(float(food["fiber_g"]) * grams / 100, 1),
            })
        return self.nutrition.create_meal({"local_date": day, "meal_type": meal_type,
                                           "status": "PLANNED", "source_type": "decision_card",
                                           "source_ref_id": card_id,
                                           "note": f"{recipe['name']} ×{servings:g}", "items": items},
                                          f"decision-{card_id}")

    def _expire(self, card: DecisionCard, code: str, message: str) -> None:
        self.repository.update(card.closed(DecisionCard.EXPIRED, self.clock()))
        raise ApiError(code, message, 409)

    def accept(self, card_id: str, data: dict | None = None) -> dict:
        """采纳：调用现有接口改计划 → 回读账本验证 → 标记 ACCEPTED。重复采纳幂等返回。"""
        data = data or {}
        card = self.repository.get(USER_ID, card_id)
        if card is None:
            raise ApiError("NOT_FOUND", "决策卡不存在", 404)
        if card.status == DecisionCard.ACCEPTED:
            return card.to_view()
        if not card.is_pending:
            raise ApiError("CARD_CLOSED", "该建议已失效或已忽略", 409)
        day = card.local_date
        profile = self.profile_provider()
        check_nutrition_eligibility(profile)
        check_dietary_constraints(profile)
        state = self.summary_provider(day)
        if card.action == "remove_planned":
            entries = {entry.id: entry for entry in
                       (MealEntry.from_api(meal) for meal in self.nutrition.list_meals(day))}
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
                entries = {entry.id: entry for entry in
                           (MealEntry.from_api(meal) for meal in self.nutrition.list_meals(day))}
                old = entries.get(replace_id)
                if old is not None and old.is_planned:
                    self.nutrition.delete_meal(old.id, {"version": old.version})
            meal = self._plan_from_recipe(recipe_id, meal_type, day, card.id,
                                          float(card.params.get("servings") or 1))
            applied_ref = meal["id"]
        else:
            raise ApiError("CARD_INVALID", "决策卡动作无效", 500)
        verify = self.summary_provider(day)
        remaining = round(float(verify["energy"]["remaining_kcal"]), 1)
        accepted = card.accepted(applied_ref, self.clock())
        self.repository.update(accepted)
        view = accepted.to_view()
        view["applied"] = applied_ref
        view["verification"] = {
            "remaining_kcal": remaining,
            "within_budget": remaining >= 0,
            "protein_g": round(float(verify["macros"]["protein_g"]), 1),
            "planned_meals": len(self._planned_meals(day)),
            "ok": remaining >= 0,
        }
        return view

    def dismiss(self, card_id: str) -> dict:
        card = self.repository.get(USER_ID, card_id)
        if card is None:
            raise ApiError("NOT_FOUND", "决策卡不存在", 404)
        if card.is_pending:
            card = card.closed(DecisionCard.DISMISSED, self.clock())
            self.repository.update(card)
        return card.to_view()


_default_service: DecisionCardService | None = None


def _service() -> DecisionCardService:
    global _default_service
    if _default_service is None:
        _default_service = DecisionCardService()
    return _default_service


def today_card(trigger: str = "page_open", day: str | None = None) -> dict | None:
    return _service().today_card(trigger, day)


def accept(card_id: str, data: dict | None = None) -> dict:
    return _service().accept(card_id, data)


def dismiss(card_id: str) -> dict:
    return _service().dismiss(card_id)
