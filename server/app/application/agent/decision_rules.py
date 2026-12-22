"""今日决策卡的确定性规则（§2.7）——面向对象版本：抽象规则 + 三个可替换实现。

`DecisionRule` 定义协议（rule_id / priority / evaluate），`BudgetRule`、`ProteinRule`、
`RepeatRule` 各自封装条件与卡片文案；`evaluate()` 按优先级遍历规则，命中即返回。
新增规则只需实现 `DecisionRule` 并加入 `RULES`，不改服务代码（开闭原则）。

规则只读决策上下文、不写库；模型（若配置）只负责润色结论，未配置时使用这里的模板文案。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

MEAL_LABELS = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "snack": "加餐"}
MIN_MEAL_KCAL = 250.0
PROTEIN_GAP_RATIO = 0.6
REPEAT_THRESHOLD = 3
MAX_CARDS_PER_DAY = 2


def _kcal(value) -> str:
    return f"{float(value or 0):.0f} kcal"


class DecisionRule(ABC):
    """一条主动决策规则的协议。"""

    rule_id: str
    priority: int

    @abstractmethod
    def evaluate(self, ctx: dict) -> dict | None:
        """命中返回卡片草案（rule_id/action/title/reason/evidence/params/alternatives），否则 None。"""


class BudgetRule(DecisionRule):
    """R1：剩余预算不够再吃一餐，但今天还留着计划餐 → 建议先移除。"""

    rule_id = "R1"
    priority = 1

    def evaluate(self, ctx: dict) -> dict | None:
        if not ctx["has_target"] or not ctx["planned"]:
            return None
        remaining = float(ctx["remaining_kcal"])
        if remaining >= MIN_MEAL_KCAL:
            return None
        meal = max(ctx["planned"], key=lambda m: (m["kcal"], m["id"]))
        label = MEAL_LABELS.get(meal["meal_type"], "这一餐")
        return {
            "rule_id": self.rule_id, "priority": self.priority, "action": "remove_planned",
            "title": f"今天预算只剩 {remaining:.0f} kcal，建议取消计划中的{label}",
            "reason": "剩余预算不足以容纳这份计划餐，先移除可以避免今天超标。",
            "evidence": [
                {"label": "剩余预算", "value": _kcal(remaining)},
                {"label": "计划餐", "value": f"{meal['title']} {_kcal(meal['kcal'])}"},
            ],
            "params": {"meal_id": meal["id"], "meal_type": meal["meal_type"]},
            "alternatives": [],
        }


class ProteinRule(DecisionRule):
    """R2：今天练过力量且蛋白质摄入低于目标 60% → 建议补一份高蛋白菜。"""

    rule_id = "R2"
    priority = 2

    def evaluate(self, ctx: dict) -> dict | None:
        if not ctx["has_target"] or not ctx["candidates"]:
            return None
        if float(ctx["strength_kcal"]) <= 0 and float(ctx["training_volume"]) <= 0:
            return None
        target_protein = float(ctx["target"].get("protein_g") or 0)
        if target_protein <= 0:
            return None
        protein = float(ctx["protein_g"])
        if protein >= target_protein * PROTEIN_GAP_RATIO:
            return None
        remaining = float(ctx["remaining_kcal"])
        if remaining < 150:
            return None
        pool = [c for c in ctx["candidates"] if c["kcal"] <= remaining + 100]
        if not pool:
            return None
        pool.sort(key=lambda c: (-c["protein_g"], c["kcal"], c["recipe_id"]))
        best = pool[0]
        meal_type = ctx["next_meal_type"]
        label = MEAL_LABELS.get(meal_type, "下一餐")
        existing = next((m for m in ctx["planned"] if m["meal_type"] == meal_type), None)
        gap = max(0.0, target_protein - protein)
        return {
            "rule_id": self.rule_id, "priority": self.priority, "action": "plan_meal",
            "title": f"今天已练 {float(ctx['workout_minutes']):.0f} 分钟，蛋白质还差 {gap:.0f} g，{label}建议{best['name']}",
            "reason": "力量训练后蛋白质缺口较大，从符合预算、场景和忌口的候选里选了蛋白质最高的一份。",
            "evidence": [
                {"label": "今日训练",
                 "value": f"{float(ctx['workout_minutes']):.0f} 分钟 / 力量 {float(ctx['strength_kcal']):.0f} kcal"},
                {"label": "蛋白质", "value": f"{protein:.0f} / {target_protein:.0f} g"},
                {"label": "剩余预算", "value": _kcal(remaining)},
                {"label": "候选营养",
                 "value": f"{best['name']} {_kcal(best['kcal'])} / 蛋白 {best['protein_g']:.1f} g"},
            ],
            "params": {"recipe_id": best["recipe_id"], "meal_type": meal_type,
                       "replace_meal_id": existing["id"] if existing else None, "servings": 1},
            "alternatives": [{"recipe_id": c["recipe_id"], "name": c["name"], "kcal": c["kcal"],
                              "protein_g": c["protein_g"]} for c in pool[1:4]],
        }


class RepeatRule(DecisionRule):
    """R3：计划餐里的菜近 7 天已出现 3 次以上 → 建议换一个没吃过的同约束候选。"""

    rule_id = "R3"
    priority = 3

    def evaluate(self, ctx: dict) -> dict | None:
        if not ctx["planned"] or not ctx["candidates"]:
            return None
        remaining = float(ctx["remaining_kcal"]) if ctx["has_target"] else None
        for meal in ctx["planned"]:
            recipe_id = meal.get("recipe_id")
            if not recipe_id or ctx["recent"].get(recipe_id, 0) < REPEAT_THRESHOLD:
                continue
            pool = [c for c in ctx["candidates"]
                    if c["recipe_id"] != recipe_id and ctx["recent"].get(c["recipe_id"], 0) == 0
                    and (remaining is None or c["kcal"] <= remaining + 100)]
            if not pool:
                continue
            pool.sort(key=lambda c: (-c["protein_g"], c["kcal"], c["recipe_id"]))
            best = pool[0]
            label = MEAL_LABELS.get(meal["meal_type"], "这一餐")
            return {
                "rule_id": self.rule_id, "priority": self.priority, "action": "plan_meal",
                "title": f"{label}又安排「{meal['title']}」，近 7 天已吃 {ctx['recent'][recipe_id]} 次，建议换成{best['name']}",
                "reason": "同一道菜近期重复出现，换一个同样满足预算与忌口、且近 7 天没吃过的候选。",
                "evidence": [
                    {"label": "重复次数", "value": f"{meal['title']} 近 7 天 {ctx['recent'][recipe_id]} 次"},
                    {"label": "候选营养",
                     "value": f"{best['name']} {_kcal(best['kcal'])} / 蛋白 {best['protein_g']:.1f} g"},
                ],
                "params": {"recipe_id": best["recipe_id"], "meal_type": meal["meal_type"],
                           "replace_meal_id": meal["id"], "servings": 1},
                "alternatives": [{"recipe_id": c["recipe_id"], "name": c["name"], "kcal": c["kcal"],
                                  "protein_g": c["protein_g"]} for c in pool[1:4]],
            }


RULES: tuple[DecisionRule, ...] = (BudgetRule(), ProteinRule(), RepeatRule())


def evaluate(ctx: dict, rules: tuple[DecisionRule, ...] = RULES) -> dict | None:
    """按优先级返回第一条命中的规则草案；没有命中返回 None。"""
    for rule in rules:
        draft = rule.evaluate(ctx)
        if draft is not None:
            return draft
    return None
