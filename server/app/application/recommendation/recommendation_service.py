"""推荐与对话服务门面：封装餐单推荐与多智能体饮食对话用例。"""
from __future__ import annotations

from app.application.recommendation import chat as _chat
from app.application.recommendation import service as _recommendation


class RecommendationService:
    def recommend(self, data: dict) -> dict:
        return _recommendation.recommend(data)

    def get_recommendations(self, session_id: str) -> dict:
        return _recommendation.get_recommendations(session_id)

    def recipe_detail(self, recipe_id: str) -> dict:
        return _recommendation.recipe_detail(recipe_id)

    def new_chat(self) -> dict:
        return _chat.new_chat()

    def get_chat(self, chat_id: str) -> dict:
        return _chat.get_chat(chat_id)

    def send_message(self, chat_id: str, content: str, *, operation=None) -> dict:
        return _chat.send_message(chat_id, content, operation=operation)
