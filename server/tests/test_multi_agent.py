"""Unit & HTTP tests for 3-layer memory, R4/R5 elastic rules, and 3-role AgentOrchestrator."""
from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from app.agent.memory import MemoryManager
from app.agent.orchestrator import AgentOrchestrator, PerceptionAgent, PlannerAgent, SafetyCriticAgent
from app.agent.trace import TraceRepository
from app.api.http import NutriPulseServer
from app.application.agent.decision_card import DecisionCardService
from app.application.analytics.service import day_summary
from app.application.fitness import service as fitness
from app.application.profile.service import add_measurement, get_profile, preview_goal, set_goal, update_profile
from app.application.recommendation.chat import _safe_recipes
from app.infrastructure.agent.provider import ModelProvider
from app.infrastructure.db.database import connect, migrate, transaction
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import USER_ID, today
from tests.profile_fixture import confirm_nutrition_scope


class _ScriptedProvider(ModelProvider):
    """Deterministic multi-round LLM stub for testing SafetyCritic rejection -> retry -> pass."""

    def __init__(self, responses: list[dict | Exception]):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def configured(self) -> bool:
        return True

    def model_name(self, agent_type: str) -> str:
        return "scripted-test-llm"

    def invoke(self, agent_type: str, payload: dict, timeout: int = 45, *, operation=None) -> dict:
        self.calls.append({"agent_type": agent_type, "payload": payload})
        nxt = self._responses.pop(0) if self._responses else {"reply": "好的", "proposal": None}
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class MultiAgentAndElasticRulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "multi_agent.sqlite3")
        self.env = patch.dict(
            os.environ,
            {
                "NUTRIPULSE_DB": self.db_path,
                "NUTRIPULSE_WEATHER_DISABLED": "1",
                "NUTRIPULSE_LLM_API_KEY": "",
                "NUTRIPULSE_AGENT_URL": "",
            },
            clear=False,
        )
        self.env.start()
        migrate()
        seed()
        confirm_nutrition_scope("1998-05-01")
        update_profile(
            {
                "version": get_profile()["profile"]["version"],
                "display_name": "测试用户",
                "birth_date": "1998-05-01",
                "formula_sex": "male",
                "height_cm": 178,
                "activity_level": "light",
            }
        )
        add_measurement({"version": get_profile()["measurements_version"], "weight_kg": 72.0})
        set_goal(
            {
                "goal_type": "fat_loss",
                "preview_fingerprint": preview_goal({"goal_type": "fat_loss"})["input_fingerprint"],
            }
        )

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_checkin_distills_episodic_memory_and_triggers_r4_elastic_reschedule(self):
        plans = fitness.list_plans()
        self.assertTrue(plans)
        fitness.enroll(plans[0]["id"], today())

        mem = MemoryManager()
        traces = TraceRepository()
        svc = DecisionCardService(memory_manager=mem, trace_repository=traces)

        checkin = mem.submit_checkin(
            {
                "energy_level": 1,
                "tags": ["熬夜", "膝盖不适"],
                "note": "昨晚加班到两点，膝盖有点酸",
                "weather": {"city": "深圳", "temperature_c": 21.0, "weather_code": 63, "condition": "中雨", "is_rainy": True},
            }
        )
        self.assertEqual(checkin["energy_level"], 1)
        self.assertTrue(checkin["weather"]["is_rainy"])
        memories = mem.episodic.list_recent()
        self.assertGreaterEqual(len(memories), 2)
        self.assertTrue(any("膝盖不适" in m.summary for m in memories))

        card = svc.today_card("checkin_saved")
        self.assertIsNotNone(card)
        self.assertEqual(card["rule_id"], "R4")
        self.assertEqual(card["action"], "reschedule_session")
        self.assertIn("trace", card)
        self.assertEqual(card["trace"]["steps"][0]["agent"], "PerceptionAgent")

        accepted = svc.accept(card["id"])
        self.assertEqual(accepted["status"], "ACCEPTED")
        self.assertTrue(accepted["verification"]["ok"])
        self.assertIn(accepted["verification"]["mode"], ("shifted", "downgraded_recovery"))

        # Verify DB actually updated the scheduled session AND fitness.active_plan() reads cleanly!
        with connect() as db:
            row = db.execute(
                "SELECT scheduled_date, overrides_json FROM plan_session_instances WHERE id=?",
                (card["params"]["session_id"],),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertNotEqual(row["overrides_json"], "[]")
        active = fitness.active_plan(today())
        self.assertIsNotNone(active)
        self.assertIsInstance(active["week_sessions"], list)

    def test_r5_micro_activation_triggers_after_inactivity_and_logs_gentle_workout(self):
        three_days_ago = (date.fromisoformat(today()) - timedelta(days=3)).isoformat()
        fitness.create_workout(
            {
                "version": fitness.workout_context()["version"],
                "local_date": three_days_ago,
                "workout_type": "running",
                "intensity": "moderate",
                "minutes": 30,
                "kcal": 240,
            },
            "seed-old-workout",
        )
        mem = MemoryManager()
        svc = DecisionCardService(memory_manager=mem)
        card = svc.today_card("page_open")
        self.assertIsNotNone(card)
        self.assertEqual(card["rule_id"], "R5")
        self.assertEqual(card["action"], "micro_activation")

        accepted = svc.accept(card["id"])
        self.assertEqual(accepted["status"], "ACCEPTED")
        self.assertGreater(accepted["verification"]["workout_minutes"], 0)
        self.assertTrue(any("微激活" in m.summary for m in mem.episodic.list_recent()))

    def test_orchestrator_critic_rejects_unsafe_proposal_and_fixes_on_round_two(self):
        state = get_profile()
        budget = day_summary(today())
        safe = _safe_recipes(state, budget)
        self.assertGreaterEqual(len(safe), 2)
        recipe_ids = list(safe.keys())
        bad_recipe_id = recipe_ids[0]
        good_recipe_id = recipe_ids[1]
        bad_name = safe[bad_recipe_id]["recipe"]["name"]

        # Round 1 proposes a recipe violating extracted dislike; Round 2 fixes to a safe alternative.
        provider = _ScriptedProvider(
            [
                {"reply": f"试试{bad_name}", "proposal": {"meal_type": "dinner", "recipe_id": bad_recipe_id}},
                {"reply": "已为你换成清爽替代方案", "proposal": {"meal_type": "dinner", "recipe_id": good_recipe_id}},
            ]
        )
        mem = MemoryManager()
        traces = TraceRepository()
        orch = AgentOrchestrator(memory_manager=mem, trace_repository=traces, provider=provider)
        ctx = mem.build_context(today(), state, budget)

        result = orch.run_meal_chat(
            chat_id="chat-test-1",
            user_content=f"晚上预算 900 千卡，不吃{bad_name[:2]}",
            history=[],
            chat_context={"safe_recipes": [{"recipe_id": k, "name": v["recipe"]["name"]} for k, v in safe.items()]},
            safe_recipes=safe,
            agent_context=ctx,
            remaining_kcal=float(budget["energy"]["remaining_kcal"]),
        )
        self.assertEqual(result["proposal"]["recipe_id"], good_recipe_id)
        self.assertEqual(result["trace"]["rounds"], 2)
        self.assertIsNone(result["trace"]["degraded_reason"])
        self.assertEqual(len(provider.calls), 2)
        self.assertIn("critic_fix_hint", provider.calls[1]["payload"]["context"])

    def test_orchestrator_degrades_to_rules_after_three_failed_rounds(self):
        state = get_profile()
        budget = day_summary(today())
        safe = _safe_recipes(state, budget)
        provider = _ScriptedProvider(
            [
                {"reply": "bad1", "proposal": {"meal_type": "dinner", "recipe_id": "INVALID-1"}},
                {"reply": "bad2", "proposal": {"meal_type": "dinner", "recipe_id": "INVALID-2"}},
                {"reply": "bad3", "proposal": {"meal_type": "dinner", "recipe_id": "INVALID-3"}},
            ]
        )
        orch = AgentOrchestrator(provider=provider)
        ctx = orch.memory.build_context(today(), state, budget)
        result = orch.run_meal_chat(
            chat_id="chat-test-2",
            user_content="晚上吃什么好",
            history=[],
            chat_context={},
            safe_recipes=safe,
            agent_context=ctx,
            remaining_kcal=float(budget["energy"]["remaining_kcal"]),
        )
        self.assertEqual(result["trace"]["rounds"], 3)
        self.assertEqual(result["trace"]["degraded_reason"], "max_critic_rounds_exceeded")
        self.assertIsNotNone(result["proposal"])
        self.assertIn(result["proposal"]["recipe_id"], safe)

    def test_http_checkins_memories_traces_and_metrics_endpoints(self):
        server = NutriPulseServer(("127.0.0.1", 0))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def call(method, path, body=None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                raw = json.dumps(body).encode("utf-8") if body is not None else None
                headers = {"Content-Type": "application/json"} if raw is not None else {}
                conn.request(method, f"/api/v1{path}", body=raw, headers=headers)
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read().decode("utf-8"))

            status, data = call("GET", "/checkins/today")
            self.assertEqual(status, 200)
            self.assertIsNone(data["data"]["checkin"])
            self.assertIn("熬夜", data["data"]["allowed_tags"])

            plans = fitness.list_plans()
            fitness.enroll(plans[0]["id"], today())
            status, posted = call("POST", "/checkins/today", {"energy_level": 1, "tags": ["膝盖不适"], "fetch_weather": False})
            self.assertEqual(status, 201)
            self.assertEqual(posted["data"]["card"]["rule_id"], "R4")

            status, mems = call("GET", "/memories")
            self.assertEqual(status, 200)
            self.assertGreaterEqual(len(mems["data"]), 1)
            mem_id = mems["data"][0]["id"]

            status, traces = call("GET", "/agent/traces?limit=10")
            self.assertEqual(status, 200)
            self.assertGreaterEqual(len(traces["data"]), 1)

            status, metrics = call("GET", "/agent/metrics")
            self.assertEqual(status, 200)
            self.assertIn("cache", metrics["data"])
            self.assertIn("traces", metrics["data"])
            self.assertGreaterEqual(metrics["data"]["traces"]["total_traces"], 1)

            status, deleted = call("DELETE", f"/memories/{mem_id}")
            self.assertEqual(status, 200)
            self.assertTrue(deleted["data"]["deleted"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_training_catalog_survives_elastic_reschedule_and_checkin_refreshes_pending_card(self):
        from app.application.fitness import service as fitness_svc
        from app.application.profile.service import training_catalog
        from app.infrastructure.db.database import transaction

        today_str = today()
        plans = fitness_svc.list_plans()
        enr = fitness_svc.enroll(plans[0]["id"], today_str)
        with transaction() as db:
            db.execute(
                """UPDATE plan_session_instances SET overrides_json=?
                   WHERE enrollment_id=? AND scheduled_date=?""",
                (
                    json.dumps([{"type": "elastic_reschedule", "from_date": today_str, "to_date": "2026-12-25"}]),
                    enr["id"],
                    today_str,
                ),
            )
        cat = training_catalog()
        self.assertIn("exercises", cat)
        self.assertGreater(len(cat["exercises"]), 0)

        # Submit low-energy check-in -> generates pending card; switching to high energy refreshes pending card.
        mm = MemoryManager()
        svc = DecisionCardService(memory_manager=mm)
        mm.submit_checkin({"energy_level": 1, "tags": ["熬夜"], "fetch_weather": False}, today_str)
        c1 = svc.today_card("checkin_saved", today_str, refresh_pending=True)
        self.assertIsNotNone(c1)
        mm.submit_checkin({"energy_level": 3, "tags": [], "fetch_weather": False}, today_str)
        c2 = svc.today_card("checkin_saved", today_str, refresh_pending=True)
        if c2 is not None:
            self.assertNotEqual(c2["id"], c1["id"])
            self.assertNotEqual(c2["rule_id"], "R4")


if __name__ == "__main__":
    unittest.main()
