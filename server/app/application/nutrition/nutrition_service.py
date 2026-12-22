"""餐食服务门面：把 nutrition 模块用例封装成对象，供决策卡/Agent 通过构造注入使用。"""
from __future__ import annotations

from app.application.nutrition import service as _nutrition


class NutritionService:
    def list_meals(self, day: str) -> list[dict]:
        return _nutrition.list_meals(day)

    def get_meal(self, meal_id: str) -> dict:
        return _nutrition.get_meal(meal_id)

    def create_meal(self, data: dict, idempotency_key: str | None = None) -> dict:
        return _nutrition.create_meal(data, idempotency_key)

    def delete_meal(self, meal_id: str, data: dict) -> dict:
        return _nutrition.delete_meal(meal_id, data)
