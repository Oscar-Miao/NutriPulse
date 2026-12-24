from __future__ import annotations

import json
import math
from contextlib import nullcontext

from app.application.analytics.service import day_summary
from app.domain.dietary import violates_pattern
from app.application.nutrition.service import create_meal
from app.application.profile.service import get_profile, check_profile_context, check_nutrition_eligibility, check_dietary_constraints
from app.application.recommendation.service import (_candidate_rows, _ingredient_nutrition,
                                                    _violates_ingredients, _within_energy_budget)
from app.agent.memory import MemoryManager
from app.agent.orchestrator import AgentOrchestrator
from app.infrastructure.agent.gateway import invoke as _default_gateway_invoke
from app.infrastructure.agent.gateway import invoke
from app.infrastructure.agent.provider import ModelProvider
from app.infrastructure.agent.operation import AgentOperation
from app.infrastructure.agent import chat_memory
from app.infrastructure.agent.sharing import POLICY_LOCK, policy_row, check_policy_version
from app.infrastructure.db.database import connect, row_dict, transaction
from app.shared.errors import ApiError, require
from app.shared.util import current_user_id, as_json, json_value, new_id, today, utc_now


def _agent_number(value, label: str, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        raise ApiError("AGENT_INVALID_RESPONSE", f"Agent {label}无效")
    require(math.isfinite(parsed) and minimum <= parsed <= maximum,
            f"Agent {label}无效", "AGENT_INVALID_RESPONSE")
    return parsed


def _safe_recipes(state: dict, budget: dict) -> dict[str, dict]:
    check_dietary_constraints(state)
    dining = state["dining"]
    excluded = {str(x).lower() for x in state["allergies"] + state["restrictions"]}
    safe = {}
    for recipe in _candidate_rows():
        if dining['preferred_scenario'] != 'any' and recipe["scenario"] != dining["preferred_scenario"]:
            continue
        cost = recipe["estimated_cost_cny"]
        if dining["max_cost_cny"] is not None and (cost is None or cost > dining["max_cost_cny"]):
            continue
        duration = recipe["prep_minutes"] + recipe["cook_minutes"]
        if recipe["scenario"] == "self_cook" and dining["max_cook_minutes"] is not None and \
                duration > dining["max_cook_minutes"]:
            continue
        if excluded & {str(x).lower() for x in json_value(recipe["allergens_json"], [])}:
            continue
        if _violates_ingredients(recipe["ingredients"], excluded):
            continue
        nutrition = _ingredient_nutrition(recipe["ingredients"])
        if budget["has_target"] and not _within_energy_budget(
                nutrition["kcal"], float(budget["energy"]["remaining_kcal"])):
            continue
        safe[recipe["id"]] = {"recipe": recipe, "nutrition": nutrition}
    return safe


def _canonical_proposal(proposal: dict, state: dict, budget: dict) -> dict:
    recipe_id = proposal.get("recipe_id")
    if recipe_id is None:
        if state["dining"]["max_cost_cny"] is not None:
            raise ApiError("HARD_CONSTRAINT_UNVERIFIED",
                           "设置单餐价格上限后，须选择可核算价格的服务端菜谱", 409)
        return proposal
    require(isinstance(recipe_id, str) and recipe_id,
            "Agent 菜谱引用无效", "AGENT_INVALID_RESPONSE")
    safe = _safe_recipes(state, budget).get(recipe_id)
    if safe is None:
        raise ApiError("HARD_CONSTRAINT_VIOLATION", "菜谱不再符合价格、食材或营养预算，请重新选择", 409)
    recipe = safe["recipe"]
    items = []
    for ingredient in recipe["ingredients"]:
        grams = float(ingredient["grams"])
        part = {"name": ingredient["name"], "food_id": ingredient["food_id"],
                "grams": grams, "allergens": json_value(ingredient["allergens_json"], [])}
        for field in ("kcal", "carb_g", "protein_g", "fat_g", "fiber_g"):
            part[field] = round(float(ingredient[field]) * grams / 100, 1)
        items.append(part)
    return {"meal_type": proposal.get("meal_type"), "recipe_id": recipe_id,
            "recipe_name": recipe["name"], "estimated_cost_cny": recipe["estimated_cost_cny"],
            "items": items}


def _check_proposal(proposal: dict, state: dict, budget: dict) -> None:
    check_dietary_constraints(state)
    require(proposal.get("meal_type") in ("breakfast", "lunch", "dinner", "snack") and
            isinstance(proposal.get("items"), list) and 1 <= len(proposal["items"]) <= 30,
            "Agent 方案格式无效", "AGENT_INVALID_RESPONSE")
    excluded = {str(x).lower() for x in state["allergies"] + state["restrictions"]}
    with connect() as db:
        foods = {row["id"].lower(): dict(row) for row in db.execute("SELECT * FROM food_items")}
        by_name = {row["name"].lower(): row for row in foods.values()}
    total_kcal = 0.0
    for item in proposal["items"]:
        require(isinstance(item, dict) and isinstance(item.get("name"), str) and
                1 <= len(item["name"].strip()) <= 100, "Agent 食物项无效", "AGENT_INVALID_RESPONSE")
        name = item["name"].strip().lower()
        _agent_number(item.get("grams"), "食物克数", 0.01, 10000)
        total_kcal += _agent_number(item.get("kcal"), "食物热量", 0, 20000)
        for nutrient in ("carb_g", "protein_g", "fat_g", "fiber_g"):
            if nutrient in item and item[nutrient] is not None:
                _agent_number(item[nutrient], nutrient, 0, 2000)
        food = foods.get(str(item.get("food_id", "")).lower()) or by_name.get(name)
        declared = item.get("allergens", [])
        require(isinstance(declared, list) and all(isinstance(x, str) for x in declared),
                "Agent 过敏原字段无效", "AGENT_INVALID_RESPONSE")
        actual_allergens = set(json.loads(food["allergens_json"])) if food else set()
        if excluded and food is not None and name != food["name"].lower():
            raise ApiError("HARD_CONSTRAINT_UNVERIFIED", "食物名称与已核验食材不一致，无法确认过敏安全", 409)
        tokens = {name, str(item.get("food_id", "")).lower()} | actual_allergens | {x.lower() for x in declared}
        if food and excluded and not food['verified']:
            raise ApiError('HARD_CONSTRAINT_UNVERIFIED', '食材未经核验，不能确认满足当前限制', 409)
        if food and violates_pattern({food['id']}, excluded):
            raise ApiError('HARD_CONSTRAINT_VIOLATION', '方案不符合当前饮食模式或认证要求', 409)
        if excluded & tokens:
            raise ApiError("HARD_CONSTRAINT_VIOLATION", "方案触及过敏原或忌口，已拦截", 409)
        if excluded and food is None:
            raise ApiError("HARD_CONSTRAINT_UNVERIFIED", "方案含未核验食材，无法确认过敏安全", 409)
    if budget["has_target"] and not _within_energy_budget(
            total_kcal, float(budget["energy"]["remaining_kcal"])):
        raise ApiError("HARD_CONSTRAINT_VIOLATION", "方案超出当日剩余热量，请重新调整", 409)


def new_chat() -> dict:
    profile = get_profile()["profile"]
    ident = new_id()
    with POLICY_LOCK, transaction() as db:
        db.execute("INSERT INTO chat_sessions(id,user_id,purpose,profile_version,last_activity_at) VALUES (?,?,'meal_decision',?,?)",
                   (ident, current_user_id(), profile["profile_version"], utc_now()))
        if policy_row(db)['chat_retention_days'] == 0:
            chat_memory.put_messages(ident, [])
    return {"id": ident, "status": "ACTIVE", "messages": []}


def get_chat(chat_id: str) -> dict:
    with POLICY_LOCK, connect() as db:
        session = row_dict(db.execute("SELECT * FROM chat_sessions WHERE id=? AND user_id=?", (chat_id, current_user_id())).fetchone())
        if not session:
            raise ApiError("NOT_FOUND", "对话不存在", 404)
        policy = policy_row(db)
        retained = policy['chat_retention_days'] > 0
        memory = chat_memory.messages(chat_id) if not retained else None
        messages = [dict(r) for r in db.execute("""SELECT * FROM chat_messages WHERE session_id=?
            AND datetime(created_at)>datetime('now',?) ORDER BY created_at,rowid""",
                                               (chat_id, f"-{policy['chat_retention_days']} days"))] if retained else (memory or [])
        pending = db.execute("""SELECT id,status FROM agent_tasks WHERE user_id=? AND kind='food_chat'
            AND scope_key=? AND status IN ('QUEUED','PROCESSING')""", (current_user_id(), chat_id)).fetchone()
    for message in messages:
        if 'structured_payload_json' in message:
            message["structured_payload"] = json.loads(message.pop("structured_payload_json")) if message["structured_payload_json"] else None
    return {"session": session, "messages": messages,
            "pending_task": dict(pending) if pending else None,
            'history_retained': retained, 'context_expired': not retained and memory is None,
            'policy_version': policy['version']}


def send_message(chat_id: str, content: str, *, operation: AgentOperation | None = None) -> dict:
    session = get_chat(chat_id)
    require(session["session"]["status"] == "ACTIVE", "对话已结束")
    require(not session['context_expired'], '此未保存会话已过期，请新建对话', 'CHAT_CONTEXT_EXPIRED')
    if operation is None:
        # Task submissions validate this before enqueueing; direct callers enter here.
        require(isinstance(content, str) and 1 <= len(content.strip()) <= 1000, "消息需在 1-1000 字之间")
    content = content.strip()
    state = get_profile()
    check_nutrition_eligibility(state)
    budget = day_summary(today())
    with connect() as db:
        catalog = [{"id": r["id"], "name": r["name"]} for r in db.execute("SELECT id,name FROM food_items ORDER BY id")]
    safe_recipes = _safe_recipes(state, budget)
    history = [{"role": m["role"], "content": m["content_redacted"]} for m in session["messages"][-12:]]
    chat_context = {
        "goal_type": state["goal"]["goal_type"] if state["goal"] else None,
        "remaining_kcal": budget["energy"]["remaining_kcal"],
        "dining": state["dining"],
        "allergies": state["allergies"],
        "restrictions": state["restrictions"],
        "preferences": state["preferences"],
        "known_foods": catalog,
        "safe_recipes": [
            {
                "recipe_id": key,
                "name": value["recipe"]["name"],
                "estimated_cost_cny": value["recipe"]["estimated_cost_cny"],
                "nutrition": value["nutrition"],
            }
            for key, value in safe_recipes.items()
        ],
    }
    if invoke is not _default_gateway_invoke:
        # Preserve unit tests that directly monkeypatch app.application.recommendation.chat.invoke.
        response = invoke(
            "food_chat",
            {
                "messages": history + [{"role": "user", "content": content}],
                "context": chat_context,
                "instruction": "用中文多轮澄清并提出饮食方案。只返回 JSON：reply 字符串；可选 proposal 对象。",
            },
            operation=operation,
        )
    else:
        orchestrator = AgentOrchestrator()
        agent_context = orchestrator.memory.build_context(today(), state, budget)
        remaining_val = float(budget["energy"]["remaining_kcal"]) if budget["has_target"] else None
        response = orchestrator.run_meal_chat(
            chat_id=chat_id,
            user_content=content,
            history=history,
            chat_context=chat_context,
            safe_recipes=safe_recipes,
            agent_context=agent_context,
            remaining_kcal=remaining_val,
            operation=operation,
            allow_fallback_on_unavailable=False,
        )
    reply = response.get("reply")
    require(isinstance(reply, str) and 1 <= len(reply) <= 4000, "Agent 回复格式无效", "AGENT_INVALID_RESPONSE")
    proposal = response.get("proposal")
    if proposal is not None:
        require(isinstance(proposal, dict), "Agent 方案格式无效", "AGENT_INVALID_RESPONSE")
        proposal = _canonical_proposal(proposal, state, budget)
    result = {"reply": reply, "proposal": proposal, "chat_id": chat_id, "trace": response.get("trace")}
    with POLICY_LOCK:
        with operation.lock if operation else nullcontext(), transaction() as db:
            check_policy_version(db, session['policy_version'])
            if operation:
                operation.check_active(db)
            check_profile_context(db, state)
            live = db.execute('SELECT status FROM chat_sessions WHERE id=? AND user_id=?', (chat_id, current_user_id())).fetchone()
            require(live is not None and live['status'] == 'ACTIVE', '对话已结束或已清除')
            if proposal is not None:
                _check_proposal(proposal, state, day_summary(today()))
            retained = policy_row(db)['chat_retention_days'] > 0
            if retained:
                db.execute("INSERT INTO chat_messages(id,session_id,role,content_redacted) VALUES (?,?,?,?)",
                           (new_id(), chat_id, "user", content))
                db.execute("""INSERT INTO chat_messages(id,session_id,role,content_redacted,structured_payload_json)
                    VALUES (?,?,?,?,?)""", (new_id(), chat_id, "assistant", reply,
                                            as_json(proposal) if proposal is not None else None))
            db.execute('UPDATE chat_sessions SET last_activity_at=? WHERE id=?', (utc_now(), chat_id))
            if operation:
                operation.complete(db, result, persist_result=retained)
        if not retained:
            chat_memory.put_messages(chat_id, session['messages'] + [
                {'role': 'user', 'content_redacted': content, 'structured_payload': None},
                {'role': 'assistant', 'content_redacted': reply, 'structured_payload': proposal}])
            if operation:
                chat_memory.put_result(operation.id, chat_id, result)
    return result


def close_chat(chat_id: str) -> dict:
    with POLICY_LOCK, transaction() as db:
        session = db.execute('SELECT status FROM chat_sessions WHERE id=? AND user_id=?', (chat_id, current_user_id())).fetchone()
        if session is None:
            raise ApiError('NOT_FOUND', '对话不存在', 404)
        retained = policy_row(db)['chat_retention_days'] > 0
        if retained:
            return {'id': chat_id, 'status': session['status'], 'history_retained': True}
        db.execute("""UPDATE chat_sessions SET status='CLOSED',ended_at=? WHERE id=? AND status='ACTIVE'""",
                   (utc_now(), chat_id))
        chat_memory.clear_chat(chat_id)
    return {'id': chat_id, 'status': 'CLOSED' if session['status'] == 'ACTIVE' else session['status'],
            'history_retained': False}


def accept_proposal(chat_id: str, idempotency_key: str | None = None) -> dict:
    with POLICY_LOCK:
        chat = get_chat(chat_id)
        with connect() as db:
            previous = db.execute("""SELECT id,status,deleted_at FROM meals WHERE user_id=?
                AND source_type='chat_agent' AND source_ref_id=?""", (current_user_id(), chat_id)).fetchone()
        if previous:
            if previous["deleted_at"] is not None:
                raise ApiError("ALREADY_REMOVED", "这份对话方案已删除；请重新开始对话", 409)
            return {"meal_id": previous["id"], "status": previous["status"]}
        require(chat["session"]["status"] == "ACTIVE", "对话已结束")
        proposals = [m["structured_payload"] for m in chat["messages"] if m["role"] == "assistant" and m["structured_payload"]]
        require(bool(proposals), "对话尚无可确认方案")
        proposal = proposals[-1]
        state = get_profile()
        check_nutrition_eligibility(state)
        budget = day_summary(today())
        if proposal.get("recipe_id"):
            refreshed = _canonical_proposal(proposal, state, budget)
            if refreshed != proposal:
                raise ApiError("HARD_CONSTRAINT_VIOLATION", "菜谱数据已变化，请重新确认方案", 409)
        else:
            proposal = _canonical_proposal(proposal, state, budget)
        _check_proposal(proposal, state, budget)
        items = []
        for item in proposal["items"]:
            recorded = {"display_name": item["name"], "amount": item["grams"],
                        "unit": "g", "grams": item["grams"], "kcal": item["kcal"]}
            for key in ("carb_g", "protein_g", "fat_g", "fiber_g"):
                if key in item and item[key] is not None:
                    recorded[key] = item[key]
            items.append(recorded)
        # The chat session is the business idempotency boundary, not a fresh
        # client-generated request key on every tap.
        meal = create_meal({"meal_type": proposal["meal_type"], "status": "PLANNED", "items": items,
                            "source_type": "chat_agent", "source_ref_id": chat_id},
                           f"chat-{chat_id}")
        with transaction() as db:
            db.execute("UPDATE chat_sessions SET status='ACCEPTED',ended_at=? WHERE id=?", (utc_now(), chat_id))
        chat_memory.clear_chat(chat_id)
        return {"meal_id": meal["id"], "status": "PLANNED"}
