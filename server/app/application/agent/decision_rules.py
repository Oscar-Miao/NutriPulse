"""今日决策卡的确定性规则（R1-R5）——面向对象策略模式实现（报告第 7 & 16 章）。

`DecisionRule` 定义统一抽象协议（rule_id / priority / evaluate）：
- R4 `ElasticRecoveryRule`（priority=0，反断签弹性止损）：低精力/伤痛/雨天 + 今日有计划训练 → 主动顺延或降级为 10 分钟恢复拉伸；
- R1 `BudgetRule`（priority=1）：剩余预算不足但仍有计划餐 → 移除最高热量计划餐；
- R2 `ProteinRule`（priority=2）：力量训练日蛋白缺口 → 推荐最高蛋白安全菜谱；
- R3 `RepeatRule`（priority=3）：计划餐近 7 天重复 ≥ 3 次 → 替换为未吃过的安全候选；
- R5 `MicroActivationRule`（priority=5，零摩擦防破窗）：连续 ≥ 2 天未训练且当日步数偏低 → 推送 10 分钟最小微行动。

新增规则只需实现 `DecisionRule` 子类并加入 `RULES`，不修改服务编排代码（开闭原则）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

MEAL_LABELS = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "snack": "加餐"}
MIN_MEAL_KCAL = 250.0
PROTEIN_GAP_RATIO = 0.6
REPEAT_THRESHOLD = 3
MAX_CARDS_PER_DAY = 2
INACTIVE_DAYS_THRESHOLD = 2
LOW_STEPS_THRESHOLD = 2000


def _kcal(value) -> str:
    return f"{float(value or 0):.0f} kcal"


class DecisionRule(ABC):
    """一条主动决策规则的协议。"""

    rule_id: str
    priority: int

    @abstractmethod
    def evaluate(self, ctx: dict) -> dict | None:
        """命中返回卡片草案（rule_id/action/title/reason/evidence/params/alternatives），否则 None。"""


class ElasticRecoveryRule(DecisionRule):
    """R4（反断签弹性止损）：低精力、伤痛不适或雨天，且今日有未完成计划训练 → 主动顺延或改恢复拉伸。"""

    rule_id = "R4"
    priority = 0

    def evaluate(self, ctx: dict) -> dict | None:
        session = ctx.get("today_scheduled_session")
        if not session:
            return None
        checkin = ctx.get("checkin")
        weather = ctx.get("weather")
        triggers: list[str] = []
        evidence: list[dict] = [{"label": "原定训练", "value": f"{session['plan_name']} · {session['title']}"}]

        if checkin:
            if checkin.get("energy_level") == 1:
                triggers.append("低精力/疲惫")
                evidence.append({"label": "今日状态", "value": "低电量 / 疲惫"})
            injury_tags = [t for t in checkin.get("tags", []) if t in ("膝盖不适", "肩颈酸痛", "腰背不适", "身体酸痛", "受伤", "生病")]
            if injury_tags:
                triggers.append("、".join(injury_tags))
                evidence.append({"label": "身体不适", "value": "、".join(injury_tags)})
            if "熬夜" in checkin.get("tags", []) or "加班" in checkin.get("tags", []):
                busy = [t for t in checkin.get("tags", []) if t in ("熬夜", "加班")]
                triggers.append("、".join(busy))
                evidence.append({"label": "生活负荷", "value": "、".join(busy)})
        if weather and weather.get("is_rainy"):
            triggers.append(f"天气{weather.get('condition', '有雨')}")
            evidence.append({"label": "实时天气", "value": f"{weather.get('city', '')} {weather.get('condition', '有雨')} {weather.get('temperature_c', '')}°C".strip()})

        if not triggers:
            return None

        reason_tag = "、".join(dict.fromkeys(triggers))
        return {
            "rule_id": self.rule_id,
            "priority": self.priority,
            "action": "reschedule_session",
            "title": f"今天{reason_tag}，建议把「{session['title']}」弹性顺延并改做 10 分钟恢复",
            "reason": "状态不佳时硬撑容易受伤或中断计划。顺延高强度训练、保住恢复度本身就是自律，同意一键帮你改期吗？",
            "evidence": evidence,
            "params": {
                "session_id": session["id"],
                "session_title": session["title"],
                "mode": "shift_or_recover",
            },
            "alternatives": [],
        }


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


class MicroActivationRule(DecisionRule):
    """R5（零摩擦防破窗）：连续停练 ≥ 2 天且今日步数偏低 → 主动降级为 10 分钟微激活行动。"""

    rule_id = "R5"
    priority = 5

    def evaluate(self, ctx: dict) -> dict | None:
        if float(ctx.get("workout_minutes") or 0) > 0:
            return None
        days_since = ctx.get("days_since_last_workout")
        today_steps = ctx.get("today_steps")
        has_history = bool(ctx.get("has_workout_history"))
        checkin = ctx.get("checkin")

        # Require an explicit inactivity signal (history >= 2d ago, or synced low steps with check-in)
        inactive_enough = has_history and days_since is not None and days_since >= INACTIVE_DAYS_THRESHOLD
        low_steps_signal = today_steps is not None and today_steps < LOW_STEPS_THRESHOLD
        if not (inactive_enough and (today_steps is None or low_steps_signal)):
            if not (checkin is not None and low_steps_signal):
                return None

        injury = bool(checkin and any(t in ("膝盖不适", "受伤", "生病") for t in checkin.get("tags", [])))
        activity_title = "5 分钟坐姿肩颈与呼吸放松" if injury else "下楼轻松散步 10 分钟"
        workout_type = "yoga" if injury else "walking"
        minutes = 5 if injury else 10
        evidence = []
        if days_since is not None:
            evidence.append({"label": "停练间隔", "value": f"已连续 {days_since} 天未记录训练"})
        if today_steps is not None:
            evidence.append({"label": "今日步数", "value": f"{today_steps} 步（偏低）"})
        evidence.append({"label": "最小行动", "value": activity_title})

        return {
            "rule_id": self.rule_id,
            "priority": self.priority,
            "action": "micro_activation",
            "title": f"不用追求完美大课，今天先完成「{activity_title}」激活一下？",
            "reason": "连续几天没动最容易产生负罪感而彻底放弃。把门槛降到最低，只要动起来就是胜利。",
            "evidence": evidence,
            "params": {
                "workout_type": workout_type,
                "intensity": "low",
                "minutes": minutes,
                "label": activity_title,
            },
            "alternatives": [],
        }


RULES: tuple[DecisionRule, ...] = (
    ElasticRecoveryRule(),
    BudgetRule(),
    ProteinRule(),
    RepeatRule(),
    MicroActivationRule(),
)


def evaluate(ctx: dict, rules: tuple[DecisionRule, ...] = RULES) -> dict | None:
    """按优先级返回第一条命中的规则草案；没有命中返回 None。"""
    for rule in rules:
        draft = rule.evaluate(ctx)
        if draft is not None:
            return draft
    return None
