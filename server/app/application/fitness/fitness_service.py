"""健身服务门面：将 fitness 模块用例封装为面向对象服务类（与 NutritionService 对齐）。"""
from __future__ import annotations

from app.application.fitness import service as _fitness


class FitnessService:
    def list_plans(self, level: str | None = None, goal_type: str | None = None, personal: bool = False) -> list[dict]:
        return _fitness.list_plans(level=level, goal_type=goal_type, personal=personal)

    def enroll(self, plan_id: str, start_date: str | None = None,
               training_version: str | None = None, idempotency_key: str | None = None) -> dict:
        return _fitness.enroll(plan_id, start_date, training_version, idempotency_key)

    def active_plan(self, day: str | None = None) -> dict | None:
        return _fitness.active_plan(day)

    def workout_context(self) -> dict:
        return _fitness.workout_context()

    def create_workout(self, data: dict, idempotency_key: str | None = None) -> dict:
        return _fitness.create_workout(data, idempotency_key)

    def list_workouts(self, day: str) -> list[dict]:
        return _fitness.list_workouts(day)
