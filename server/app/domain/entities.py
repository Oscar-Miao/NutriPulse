"""领域实体：承载业务状态与行为的小对象（报告第 7 章核心类）。

约定：不可变（frozen dataclass），状态变更返回新实例；只表达领域规则，
不依赖数据库、HTTP 或具体模型服务。
"""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class MealItem:
    name: str
    grams: float
    kcal: float


@dataclass(frozen=True)
class MealEntry:
    """一餐记录（计划中或已吃过）。"""

    id: str
    meal_type: str
    status: str
    note: str
    items: tuple[MealItem, ...] = ()
    version: str | None = None
    recipe_id: str | None = None

    @property
    def is_planned(self) -> bool:
        return self.status == "PLANNED"

    @property
    def title(self) -> str:
        return self.note.split(" ×")[0] or "计划餐"

    @property
    def total_kcal(self) -> float:
        return round(sum(item.kcal for item in self.items), 1)

    @classmethod
    def from_api(cls, meal: dict, recipe_id: str | None = None) -> "MealEntry":
        """从服务层返回的餐食字典构造实体。"""
        items = tuple(
            MealItem(name=str(item.get("display_name") or item.get("name") or ""),
                     grams=float(item.get("grams") or 0),
                     kcal=float(item.get("kcal") or 0))
            for item in meal.get("items", [])
        )
        return cls(id=meal["id"], meal_type=meal["meal_type"], status=meal["status"],
                   note=str(meal.get("note") or "计划餐"), items=items,
                   version=meal.get("version"), recipe_id=recipe_id)


@dataclass(frozen=True)
class DecisionCard:
    """今日决策卡：Agent 主动给出的一条可执行调整建议。"""

    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    DISMISSED = "DISMISSED"
    EXPIRED = "EXPIRED"
    SOURCE = "rules-v1"

    id: str
    local_date: str
    trigger: str
    rule_id: str
    status: str
    action: str
    title: str
    reason: str
    params: dict
    alternatives: tuple[dict, ...] = ()
    evidence: tuple[dict, ...] = ()
    applied_ref: str | None = None
    created_at: str | None = None
    decided_at: str | None = None

    @property
    def is_pending(self) -> bool:
        return self.status == self.PENDING

    def allows_recipe(self, recipe_id: str) -> bool:
        """采纳时只允许本卡推荐或备选里的菜谱。"""
        allowed = {self.params.get("recipe_id")} | {item.get("recipe_id") for item in self.alternatives}
        return recipe_id in allowed

    def accepted(self, applied_ref: str, when: str) -> "DecisionCard":
        return replace(self, status=self.ACCEPTED, applied_ref=applied_ref, decided_at=when)

    def closed(self, status: str, when: str) -> "DecisionCard":
        return replace(self, status=status, decided_at=when)

    def payload(self) -> dict:
        return {"title": self.title, "reason": self.reason, "action": self.action,
                "params": self.params, "alternatives": list(self.alternatives)}

    def to_view(self) -> dict:
        """对外（HTTP）视图。"""
        return {
            "id": self.id, "local_date": self.local_date, "trigger": self.trigger,
            "rule_id": self.rule_id, "status": self.status, "action": self.action,
            "title": self.title, "reason": self.reason, "params": self.params,
            "alternatives": list(self.alternatives), "evidence": list(self.evidence),
            "source": self.SOURCE, "applied_ref": self.applied_ref,
            "created_at": self.created_at, "decided_at": self.decided_at,
        }
