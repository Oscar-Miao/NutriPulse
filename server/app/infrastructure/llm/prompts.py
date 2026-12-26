"""Prompt templates and strict JSON extraction for OpenAI-compatible LLM calls."""
from __future__ import annotations

import json
import re
from typing import Any

from app.shared.errors import ApiError


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


class PromptRegistry:
    """Maps each NutriPulse agent_type to OpenAI chat messages and parses JSON responses."""

    SYSTEM_PROMPTS: dict[str, str] = {
        "food_vision": (
            "你是 NutriPulse 专业营养识餐助手。根据用户提供的餐食照片，识别每道食物并估算克数与营养。"
            "必须只返回一个合法 JSON 对象，禁止输出 Markdown 说明或额外文字。"
            '格式：{"items":[{"name":"食物名","estimated_grams":150,"kcal":220,"carb_g":20,'
            '"protein_g":18,"fat_g":6,"confidence":0.85,"assumptions":["估算依据"]}],"warnings":["不确定提示"]}。'
        ),
        "food_chat": (
            "你是 NutriPulse 的反焦虑饮食与运动顾问，使用温和、具体的中文回复。"
            "严格遵守用户的过敏原、忌口、热量剩余预算和单餐价格上限（绝对硬约束）。"
            "必须只返回一个合法 JSON 对象，禁止输出额外文字。"
            '格式：{"reply":"中文回复","proposal":null 或 {"meal_type":"breakfast|lunch|dinner|snack","recipe_id":"必须来自 context.safe_recipes 的 recipe_id"}}。'
            "如果用户还没明确需求，proposal 设为 null 并简洁追问；如提出方案，优先从 context.safe_recipes 选择安全菜谱。"
        ),
        "meal_recommendation": (
            "你是 NutriPulse 菜谱推荐解释助手。只能从请求的 safe_candidates 中选取 recipe_id，"
            "绝不能编造新菜谱。必须只返回一个合法 JSON 对象："
            '{"recipe_ids":["..."],"reasons_by_id":{"recipe_id":["简短中文理由"]},"modifications_by_id":{"recipe_id":["可选微调建议"]}}。'
        ),
        "workout_recovery": (
            "你是 NutriPulse 练后营养恢复助手。只能从请求的 allowed_advice 列表中挑选 1 到 3 个最优先的 ID，"
            "严禁编造新 ID 或剂量。必须只返回 JSON："
            '{"advice_ids":["protein","water"]}。'
        ),
        "nutrition_diagnosis": (
            "你是 NutriPulse 周期营养分析助手。严格依据输入 series 中的真实指标数值给出观察与建议，"
            "禁止虚构数据。注意：training_volume 仅代表力量负重容量（kg），步行/有氧/徒手活动反映在 workout_count 与 activity_kcal 中，"
            "只要 workout_count > 0 或 activity_kcal > 0 就不可表述为「训练记录缺失」。"
            "必须只返回 JSON："
            '{"observations":["1-6条简短中文观察"],"advice":[{"text":"具体可执行建议","evidence_refs":[{"period":"YYYY-MM-DD","metric":"intake_kcal|expenditure_kcal|net_kcal|bmr_kcal|activity_kcal|workout_count|training_volume|water_ml|target_days|logged_days"}]}],"confidence":0.8,"model":"deepseek"}。'
            "注意：每个 evidence_refs 中的 period 必须原样来自 series，且对应 metric 在该 period 不为 null。"
        ),
        "decision_card_polish": (
            "你是 NutriPulse 弹性生活调度官，坚持“反断签、做减法、无焦虑”的沟通风格。"
            "在不改变任何数字、菜名、训练名和事实的前提下，把卡片标题和理由润色得更有人情味、更简洁。"
            '必须只返回 JSON：{"title":"不超过36字中文标题","reason":"不超过90字中文理由"}。'
        ),
        "agent_intent_extract": (
            "你是 NutriPulse 感知代理（PerceptionAgent）。从用户自然语言与状态中提取结构化约束。"
            "必须只返回 JSON："
            '{"meal_type":null|"breakfast"|"lunch"|"dinner"|"snack","budget_kcal":null|数字,'
            '"dislikes":["忌口食材"],"tags":["疲劳/加班/膝盖不适/没空做饭等"],"prefer_light":false,'
            '"intent":"meal_plan|schedule_adjust|question"}。'
        ),
        "agent_meal_plan": (
            "你是 NutriPulse 调度规划代理（PlannerAgent）。根据上下文、安全菜谱池与历史记忆，"
            "如果收到 CriticAgent 的 fix_hint 必须严格按提示修正。"
            "必须只返回 JSON："
            '{"reply":"温和简短的中文解释","proposal":null 或 {"meal_type":"breakfast|lunch|dinner|snack","recipe_id":"必须来自 safe_recipes"}}。'
        ),
    }

    @classmethod
    def build_messages(cls, agent_type: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        system = cls.SYSTEM_PROMPTS.get(
            agent_type,
            "你是 NutriPulse 营养与健身助手，请严格依据输入数据只返回一个合法 JSON 对象。",
        )
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]

        if agent_type == "food_vision":
            image_b64 = str(payload.get("image_base64") or "")
            mime_type = str(payload.get("mime_type") or "image/jpeg")
            hint = payload.get("meal_type_hint")
            text_prompt = str(payload.get("instruction") or "请识别图中的食物并返回结构化营养 JSON。")
            if hint:
                text_prompt = f"餐别提示：{hint}。\n{text_prompt}"
            messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": text_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{image_b64}"}},
                ],
            })
            return messages

        if agent_type == "food_chat":
            context = payload.get("context") or {}
            ctx_text = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
            messages.append({"role": "system", "content": f"当前用户结构化上下文与安全菜谱池：{ctx_text}"})
            history = payload.get("messages") or []
            for item in history[-10:]:
                role = item.get("role")
                content = str(item.get("content") or "").strip()
                if role in ("user", "assistant") and content:
                    messages.append({"role": role, "content": content})
            if len(messages) == 2:
                messages.append({"role": "user", "content": "请给我一个符合预算和偏好的饮食建议。"})
            return messages

        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        messages.append({"role": "user", "content": f"输入数据（JSON）：\n{serialized}\n请只输出合法 JSON 对象。"})
        return messages

    @classmethod
    def extract_json(cls, raw_text: str) -> dict[str, Any]:
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ApiError("AGENT_INVALID_RESPONSE", "模型未返回有效内容", 502)
        text = raw_text.strip()

        for candidate in (text, *_FENCE_RE.findall(text)):
            candidate = candidate.strip()
            if not candidate:
                continue
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass

        # Fallback: locate the first balanced JSON object inside prose.
        start = text.find("{")
        while start != -1:
            depth = 0
            in_str = False
            escaped = False
            for idx in range(start, len(text)):
                ch = text[idx]
                if in_str:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            snippet = text[start : idx + 1]
                            try:
                                parsed = json.loads(snippet)
                                if isinstance(parsed, dict):
                                    return parsed
                            except ValueError:
                                break
            start = text.find("{", start + 1)

        raise ApiError("AGENT_INVALID_RESPONSE", "模型返回内容不是有效 JSON 对象", 502)
