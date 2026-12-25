"""Three-role Multi-Agent Orchestrator (Report Ch 7 & Ch 16 / sequence_meal_plan.puml).

Roles:
  1. PerceptionAgent   -- merges 3-layer memory with natural-language intent & constraint parsing.
  2. PlannerAgent      -- generates constrained meal proposals or warm-tone decision card copy.
  3. SafetyCriticAgent -- deterministic safety arbiter (allergens, budget, cost, injury redlines,
                          7-day repetition); rejects unsafe drafts with fix_hint for up to 3 rounds.

If 3 rounds still fail or LLM is unavailable (and fallback is allowed), AgentOrchestrator
gracefully degrades to deterministic safe rules and persists the full AgentTrace.
"""
from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from app.agent.memory import AgentContext, INJURY_TAGS, MemoryManager
from app.agent.trace import AgentTrace, TraceRepository, TraceStep
from app.infrastructure.agent.operation import AgentOperation
from app.infrastructure.agent.provider import ModelProvider
from app.infrastructure.llm import build_default_provider
from app.shared.errors import ApiError
from app.shared.util import new_id, utc_now


_BUDGET_RE = re.compile(r"(?:预算|不超过|控制在|最多|小于)?\s*(\d{3,4})\s*(?:千卡|大卡|kcal|卡路里)", re.IGNORECASE)
_DISLIKE_RE = re.compile(r"(?:不吃|不要|忌口|过敏|别放|讨厌)([^，。！？,.!?\s]{1,10})")
_HIGH_IMPACT_KEYWORDS = ("跑步", "冲刺", "跳跃", "波比", "深蹲", "箭步蹲", "跳绳", "高抬腿", "HIIT")
_FATAL_ERRORS = frozenset({"CANCELLED", "TIMED_OUT", "AGENT_SHARING_DISABLED", "AGENT_TIMEOUT"})


@dataclass(frozen=True)
class PerceptionOutput:
    intent: str
    meal_type: str | None = None
    budget_kcal: float | None = None
    dislikes: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    prefer_light: bool = False
    summary: str = ""

    def to_dict(self) -> dict:
        return {
            "intent": self.intent,
            "meal_type": self.meal_type,
            "budget_kcal": self.budget_kcal,
            "dislikes": list(self.dislikes),
            "tags": list(self.tags),
            "prefer_light": self.prefer_light,
            "summary": self.summary,
        }


@dataclass(frozen=True)
class CriticVerdict:
    passed: bool
    violations: tuple[str, ...] = ()
    fix_hint: str = ""


class AgentRole(ABC):
    """Abstract base class for each specialized agent in the orchestrator."""

    name: str

    @abstractmethod
    def execute(self, *args, **kwargs):
        """Run this role's step and return a structured result."""


class PerceptionAgent(AgentRole):
    """Layer-1/2/3 context aggregator and structured intent extractor."""

    name = "PerceptionAgent"

    def execute(self, text: str, context: AgentContext) -> PerceptionOutput:
        clean = (text or "").strip()
        meal_type = None
        for token, kind in (
            ("早餐", "breakfast"), ("早饭", "breakfast"),
            ("午餐", "lunch"), ("午饭", "lunch"), ("中午", "lunch"),
            ("晚餐", "dinner"), ("晚饭", "dinner"), ("晚上", "dinner"),
            ("加餐", "snack"), ("夜宵", "snack"), ("零食", "snack"),
        ):
            if token in clean:
                meal_type = kind
                break

        budget_kcal = None
        m_budget = _BUDGET_RE.search(clean)
        if m_budget:
            val = float(m_budget.group(1))
            if 100 <= val <= 3000:
                budget_kcal = val

        dislikes: list[str] = []
        for match in _DISLIKE_RE.findall(clean):
            token = match.strip("的和与、")
            if token and token not in dislikes:
                dislikes.append(token)

        tags: list[str] = list(context.working.checkin.tags) if context.working.checkin else []
        for keyword, tag in (
            ("熬夜", "熬夜"), ("没睡好", "熬夜"), ("加班", "加班"),
            ("膝盖", "膝盖不适"), ("肩颈", "肩颈酸痛"), ("腰", "腰背不适"),
            ("下雨", "下雨"), ("没空", "没空做饭"), ("太累", "熬夜"),
        ):
            if keyword in clean and tag not in tags:
                tags.append(tag)

        prefer_light = any(w in clean for w in ("清淡", "少油", "减脂", "轻食", "胃不舒服", "太累"))
        intent = "schedule_adjust" if any(w in clean for w in ("太累", "膝盖", "下雨", "不练", "改期")) else "meal_plan"

        parts = []
        if meal_type:
            parts.append(f"餐别={meal_type}")
        if budget_kcal:
            parts.append(f"预算≤{budget_kcal:.0f}kcal")
        if dislikes:
            parts.append(f"排除={','.join(dislikes)}")
        if context.working.checkin:
            parts.append(f"精力={context.working.checkin.energy_level}/3")
        if context.working.weather:
            parts.append(f"天气={context.working.weather.condition}")
        if context.episodic:
            parts.append(f"注入长期记忆{len(context.episodic)}条")
        summary = "；".join(parts) if parts else "已汇聚当日账本与画像上下文"

        return PerceptionOutput(
            intent=intent,
            meal_type=meal_type,
            budget_kcal=budget_kcal,
            dislikes=tuple(dislikes),
            tags=tuple(tags),
            prefer_light=prefer_light,
            summary=summary,
        )


class PlannerAgent(AgentRole):
    """Generates candidate meal proposals or polishes decision cards within safe bounds."""

    name = "PlannerAgent"

    def __init__(self, provider: ModelProvider | None = None):
        self._provider = provider

    def _resolve_provider(self) -> ModelProvider:
        return self._provider if self._provider is not None else build_default_provider()

    def execute(
        self,
        *,
        messages: list[dict],
        chat_context: dict,
        perception: PerceptionOutput,
        fix_hint: str = "",
        operation: AgentOperation | None = None,
    ) -> dict:
        provider = self._resolve_provider()
        enriched_context = dict(chat_context)
        enriched_context["perception"] = perception.to_dict()
        if fix_hint:
            enriched_context["critic_fix_hint"] = fix_hint
        instruction = (
            "用中文提出温和、无焦虑且严格遵守预算、过敏原、忌口与价格上限的饮食方案。"
            "只返回 JSON：reply 字符串；可选 proposal 对象含 meal_type 和 recipe_id（必须来自 safe_recipes）。"
        )
        if fix_hint:
            instruction += f" 上一轮安全仲裁未通过，请务必按此修正：{fix_hint}"
        return provider.invoke(
            "food_chat",
            {
                "messages": messages,
                "context": enriched_context,
                "instruction": instruction,
            },
            operation=operation,
        )

    def polish_card(self, draft: dict, context: AgentContext) -> dict | None:
        provider = self._resolve_provider()
        if not provider.configured():
            return None
        payload = {
            "rule_id": draft["rule_id"],
            "action": draft["action"],
            "title": draft["title"],
            "reason": draft["reason"],
            "evidence": draft.get("evidence", []),
            "context_summary": context.to_prompt_dict(),
        }
        try:
            polished = provider.invoke("decision_card_polish", payload, timeout=15)
        except ApiError:
            return None
        title = str(polished.get("title") or "").strip()
        reason = str(polished.get("reason") or "").strip()
        if not (4 <= len(title) <= 60 and 6 <= len(reason) <= 160):
            return None
        return {**draft, "title": title, "reason": reason}


class SafetyCriticAgent(AgentRole):
    """Deterministic hard-constraint verifier guarding every AI proposal."""

    name = "SafetyCriticAgent"

    def execute(
        self,
        *,
        proposal: dict | None,
        safe_recipes: dict[str, dict],
        perception: PerceptionOutput,
        remaining_kcal: float | None,
        recent_counts: dict[str, int] | None = None,
    ) -> CriticVerdict:
        if proposal is None:
            return CriticVerdict(passed=True)
        if not isinstance(proposal, dict):
            return CriticVerdict(passed=False, violations=("方案不是有效 JSON 对象",), fix_hint="proposal 必须是对象或 null")

        violations: list[str] = []
        recipe_id = proposal.get("recipe_id")
        if recipe_id is not None:
            entry = safe_recipes.get(recipe_id)
            if entry is None:
                violations.append(f"菜谱 {recipe_id} 不在当前安全候选池中")
            else:
                recipe_name = str(entry["recipe"]["name"])
                ingredient_names = " ".join(str(i.get("name", "")) for i in entry.get("ingredients", []))
                haystack = (recipe_name + " " + ingredient_names).lower()
                for dislike in perception.dislikes:
                    if dislike.lower() in haystack:
                        violations.append(f"菜谱「{recipe_name}」包含本轮排除食材「{dislike}」")
                kcal = float(entry["nutrition"]["kcal"])
                if perception.budget_kcal is not None and kcal > perception.budget_kcal + 50:
                    violations.append(
                        f"菜谱热量 {kcal:.0f} kcal 超出用户指定预算 {perception.budget_kcal:.0f} kcal"
                    )
                if remaining_kcal is not None and kcal > remaining_kcal + 100:
                    violations.append(
                        f"菜谱热量 {kcal:.0f} kcal 超出当日剩余预算 {remaining_kcal:.0f} kcal"
                    )
                if recent_counts and recent_counts.get(recipe_id, 0) >= 3:
                    fresher = [rid for rid in safe_recipes if rid != recipe_id and recent_counts.get(rid, 0) < 3]
                    if fresher:
                        violations.append(f"菜谱「{recipe_name}」近 7 天已重复 {recent_counts[recipe_id]} 次")

        if violations:
            hint = "；".join(violations) + "。请改从 safe_recipes 中选择满足所有约束的替代菜谱，或将 proposal 置为 null。"
            return CriticVerdict(passed=False, violations=tuple(violations), fix_hint=hint)
        return CriticVerdict(passed=True)

    def verify_card(self, draft: dict, context: AgentContext) -> CriticVerdict:
        allowed_actions = {"remove_planned", "plan_meal", "reschedule_session", "micro_activation"}
        violations: list[str] = []
        if draft.get("action") not in allowed_actions:
            violations.append(f"未知决策动作: {draft.get('action')}")
        if not str(draft.get("title") or "").strip():
            violations.append("决策卡标题为空")
        injury_active = bool(context.working.checkin and context.working.checkin.injury_tags) or bool(
            context.constraints.pain_notes
        )
        if injury_active and draft.get("action") == "micro_activation":
            text = f"{draft.get('title', '')} {draft.get('reason', '')}"
            if any(word in text for word in _HIGH_IMPACT_KEYWORDS):
                violations.append("当前存在伤痛反馈，禁止推荐高冲击动作")
        if violations:
            return CriticVerdict(passed=False, violations=tuple(violations), fix_hint="回退到确定性安全模板")
        return CriticVerdict(passed=True)


class AgentOrchestrator:
    """Coordinates PerceptionAgent -> PlannerAgent <-> SafetyCriticAgent with trace auditing."""

    MAX_ROUNDS = 3

    def __init__(
        self,
        memory_manager: MemoryManager | None = None,
        trace_repository: TraceRepository | None = None,
        provider: ModelProvider | None = None,
        perception: PerceptionAgent | None = None,
        planner: PlannerAgent | None = None,
        critic: SafetyCriticAgent | None = None,
    ):
        self.memory = memory_manager or MemoryManager()
        self.traces = trace_repository or TraceRepository()
        self._provider = provider
        self.perception = perception or PerceptionAgent()
        self.planner = planner or PlannerAgent(provider=provider)
        self.critic = critic or SafetyCriticAgent()

    def _provider_meta(self) -> tuple[str | None, bool]:
        p = self._provider if self._provider is not None else build_default_provider()
        cache_hit = bool(getattr(p, "last_cache_hit", False))
        inner = getattr(p, "inner", p)
        fn = getattr(inner, "model_name", None)
        model_name = fn("food_chat") if callable(fn) else type(inner).__name__
        return model_name, cache_hit

    @staticmethod
    def _fallback_meal_reply(
        safe_recipes: dict[str, dict],
        perception: PerceptionOutput,
        remaining_kcal: float | None,
        recent_counts: dict[str, int] | None,
    ) -> dict:
        candidates = []
        for rid, entry in safe_recipes.items():
            name = str(entry["recipe"]["name"])
            ing = " ".join(str(i.get("name", "")) for i in entry.get("ingredients", []))
            haystack = (name + " " + ing).lower()
            if any(d.lower() in haystack for d in perception.dislikes):
                continue
            kcal = float(entry["nutrition"]["kcal"])
            if perception.budget_kcal is not None and kcal > perception.budget_kcal + 50:
                continue
            if remaining_kcal is not None and kcal > remaining_kcal + 100:
                continue
            repeat = (recent_counts or {}).get(rid, 0)
            protein = float(entry["nutrition"]["protein_g"])
            candidates.append((repeat, -protein, kcal, rid, entry))
        candidates.sort()
        if not candidates:
            return {
                "reply": "当前安全候选池中没有完全同时满足本轮预算和忌口的菜谱，建议放宽一点预算或在饮食页手工组合食材。",
                "proposal": None,
            }
        _, _, kcal, best_id, entry = candidates[0]
        meal_type = perception.meal_type or "dinner"
        name = entry["recipe"]["name"]
        protein = float(entry["nutrition"]["protein_g"])
        return {
            "reply": (
                f"已为你按安全规则筛选出「{name}」（约 {kcal:.0f} kcal，蛋白质 {protein:.1f} g），"
                f"完全避开过敏原与忌口，点击下方卡片即可一键加入计划餐。"
            ),
            "proposal": {"meal_type": meal_type, "recipe_id": best_id},
        }

    def run_meal_chat(
        self,
        *,
        chat_id: str,
        user_content: str,
        history: list[dict],
        chat_context: dict,
        safe_recipes: dict[str, dict],
        agent_context: AgentContext,
        remaining_kcal: float | None,
        recent_counts: dict[str, int] | None = None,
        operation: AgentOperation | None = None,
        allow_fallback_on_unavailable: bool = False,
    ) -> dict:
        started = time.perf_counter()
        steps: list[TraceStep] = []

        # 1. PerceptionAgent
        perception = self.perception.execute(user_content, agent_context)
        steps.append(
            TraceStep(
                agent=self.perception.name,
                action="perceive_context",
                summary=perception.summary,
                passed=True,
                round_no=1,
                details=perception.to_dict(),
            )
        )
        if perception.dislikes:
            self.memory.episodic.record(
                category="preference",
                summary=f"对话中明确表示不吃/排除：{'、'.join(perception.dislikes)}",
                evidence={"chat_id": chat_id, "dislikes": list(perception.dislikes)},
                confidence=0.85,
                source="chat",
            )

        # Inject 3-layer memory summary into chat context for PlannerAgent
        enriched_chat_ctx = dict(chat_context)
        enriched_chat_ctx["memory_context"] = agent_context.to_prompt_dict()

        # 2. PlannerAgent <-> SafetyCriticAgent loop (max 3 rounds)
        fix_hint = ""
        final_response: dict | None = None
        degraded_reason: str | None = None
        rounds_used = 0
        messages = history + [{"role": "user", "content": user_content}]

        for round_no in range(1, self.MAX_ROUNDS + 1):
            rounds_used = round_no
            try:
                candidate = self.planner.execute(
                    messages=messages,
                    chat_context=enriched_chat_ctx,
                    perception=perception,
                    fix_hint=fix_hint,
                    operation=operation,
                )
            except ApiError as error:
                if error.code in _FATAL_ERRORS or not allow_fallback_on_unavailable:
                    raise
                degraded_reason = f"llm_fallback:{error.code}"
                steps.append(
                    TraceStep(
                        agent=self.planner.name,
                        action="generate_proposal",
                        summary=f"模型不可用（{error.code}），触发确定性规则降级",
                        passed=False,
                        round_no=round_no,
                    )
                )
                break

            proposal = candidate.get("proposal")
            proposal_desc = (
                f"提案 recipe_id={proposal.get('recipe_id')}"
                if isinstance(proposal, dict) and proposal.get("recipe_id")
                else "纯对话回复（无入账提案）"
            )
            steps.append(
                TraceStep(
                    agent=self.planner.name,
                    action="generate_proposal",
                    summary=f"第 {round_no} 轮生成：{proposal_desc}",
                    passed=True,
                    round_no=round_no,
                )
            )

            verdict = self.critic.execute(
                proposal=proposal,
                safe_recipes=safe_recipes,
                perception=perception,
                remaining_kcal=remaining_kcal,
                recent_counts=recent_counts,
            )
            steps.append(
                TraceStep(
                    agent=self.critic.name,
                    action="verify_safety",
                    summary="全部硬约束校验通过" if verdict.passed else f"拦截：{'；'.join(verdict.violations)}",
                    passed=verdict.passed,
                    round_no=round_no,
                    details={"violations": list(verdict.violations)} if verdict.violations else None,
                )
            )
            if verdict.passed:
                final_response = candidate
                break
            fix_hint = verdict.fix_hint
            if round_no == self.MAX_ROUNDS:
                degraded_reason = "max_critic_rounds_exceeded"

        # 3. Deterministic rule fallback if needed
        if final_response is None:
            final_response = self._fallback_meal_reply(safe_recipes, perception, remaining_kcal, recent_counts)
            steps.append(
                TraceStep(
                    agent="RuleFallback",
                    action="deterministic_select",
                    summary=f"已安全降级至确定性规则引擎（原因：{degraded_reason}）",
                    passed=True,
                    round_no=max(1, rounds_used),
                )
            )

        model_name, cache_hit = self._provider_meta()
        latency_ms = int((time.perf_counter() - started) * 1000)
        trace = self.traces.save(
            AgentTrace(
                id=new_id(),
                trace_type="meal_chat",
                ref_id=chat_id,
                steps=tuple(steps),
                rounds=max(1, rounds_used),
                degraded_reason=degraded_reason,
                model_name=model_name if not degraded_reason else "rules-fallback",
                cache_hit=cache_hit,
                latency_ms=latency_ms,
                created_at=utc_now(),
            )
        )
        return {
            "reply": final_response.get("reply"),
            "proposal": final_response.get("proposal"),
            "trace": trace.to_view(),
        }

    def audit_decision_card(
        self,
        *,
        card_id: str,
        draft: dict,
        agent_context: AgentContext,
        allow_polish: bool = False,
    ) -> tuple[dict, dict]:
        started = time.perf_counter()
        steps: list[TraceStep] = [
            TraceStep(
                agent=self.perception.name,
                action="perceive_daily_state",
                summary=(
                    f"感知当日状态：精力={agent_context.working.checkin.energy_level if agent_context.working.checkin else '未打卡'}，"
                    f"步数={agent_context.working.today_steps if agent_context.working.today_steps is not None else '未知'}，"
                    f"天气={agent_context.working.weather.condition if agent_context.working.weather else '未知'}"
                ),
                passed=True,
                round_no=1,
            ),
            TraceStep(
                agent=self.planner.name,
                action="evaluate_rules",
                summary=f"命中规则 {draft['rule_id']}（动作：{draft['action']}）",
                passed=True,
                round_no=1,
            ),
        ]

        final_draft = dict(draft)
        degraded_reason = None
        if allow_polish:
            polished = self.planner.polish_card(draft, agent_context)
            if polished is not None:
                final_draft = polished
                steps.append(
                    TraceStep(
                        agent=self.planner.name,
                        action="polish_copy",
                        summary="已由大模型完成无焦虑教练文案润色",
                        passed=True,
                        round_no=1,
                    )
                )

        verdict = self.critic.verify_card(final_draft, agent_context)
        if not verdict.passed:
            final_draft = dict(draft)
            degraded_reason = "card_critic_fallback"
        steps.append(
            TraceStep(
                agent=self.critic.name,
                action="verify_card_safety",
                summary="安全红线与伤病禁忌校验通过" if verdict.passed else f"触发安全拦截：{'；'.join(verdict.violations)}",
                passed=verdict.passed,
                round_no=1,
            )
        )

        model_name, cache_hit = self._provider_meta() if allow_polish else ("rules-v2", False)
        trace = self.traces.save(
            AgentTrace(
                id=new_id(),
                trace_type="decision_card",
                ref_id=card_id,
                steps=tuple(steps),
                rounds=1,
                degraded_reason=degraded_reason,
                model_name=model_name,
                cache_hit=cache_hit,
                latency_ms=int((time.perf_counter() - started) * 1000),
                created_at=utc_now(),
            )
        )
        return final_draft, trace.to_view()
