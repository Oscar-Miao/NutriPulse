import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.api.http import Handler, NutriPulseServer
from app.application.agent import decision_card, decision_rules
from app.application.analytics.service import day_summary
from app.application.nutrition.service import create_meal, list_meals
from app.application.profile.service import (add_measurement, get_profile, preview_goal,
                                             set_goal, update_profile)
from app.infrastructure.db.database import connect, migrate, transaction
from app.infrastructure.db.seed import seed
from app.shared.util import new_id, today
from tests.profile_fixture import confirm_nutrition_scope
from tests.workout_fixture import save_workout


class DecisionCardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_db = os.environ.get("NUTRIPULSE_DB")
        os.environ["NUTRIPULSE_DB"] = str(Path(self.temp.name) / "cards.sqlite3")
        migrate()
        seed()
        confirm_nutrition_scope("1998-05-01")

    def tearDown(self):
        if self.old_db is None:
            os.environ.pop("NUTRIPULSE_DB", None)
        else:
            os.environ["NUTRIPULSE_DB"] = self.old_db
        self.temp.cleanup()

    def _onboard(self):
        update_profile({"version": get_profile()["profile"]["version"], "display_name": "测试",
                        "birth_date": "1998-05-01", "formula_sex": "male", "height_cm": 178,
                        "activity_level": "light"})
        add_measurement({"version": get_profile()["measurements_version"], "weight_kg": 72.5})
        set_goal({"goal_type": "fat_loss",
                  "preview_fingerprint": preview_goal({"goal_type": "fat_loss"})["input_fingerprint"]})

    def _meal(self, kind, kcal, status="CONSUMED", day=None, source_type="manual", source_ref=None,
              note=None):
        return create_meal({"local_date": day or today(), "meal_type": kind, "status": status,
                            "source_type": source_type, "source_ref_id": source_ref, "note": note,
                            "items": [{"display_name": "测试餐", "amount": 100, "unit": "g", "kcal": kcal}]})

    def test_no_card_before_onboarding(self):
        self.assertIsNone(decision_card.today_card())

    def test_budget_rule_removes_planned_meal_and_reads_back(self):
        self._onboard()
        target_kcal = float(day_summary(today())["target"]["kcal"])
        self._meal("lunch", round(target_kcal - 100, 1))          # 只剩约 100 kcal
        planned = self._meal("dinner", 420, status="PLANNED", note="测试晚餐 ×1")
        card = decision_card.today_card()
        self.assertIsNotNone(card)
        self.assertEqual((card["rule_id"], card["action"], card["status"]), ("R1", "remove_planned", "PENDING"))
        self.assertEqual(card["params"]["meal_id"], planned["id"])
        self.assertTrue(card["evidence"])
        result = decision_card.accept(card["id"])
        self.assertEqual(result["status"], "ACCEPTED")
        self.assertEqual(result["applied"], planned["id"])
        self.assertTrue(result["verification"]["within_budget"])
        self.assertEqual(result["verification"]["planned_meals"], 0)
        remaining_ids = {m["id"] for m in list_meals(today())}
        self.assertNotIn(planned["id"], remaining_ids)
        again = decision_card.accept(card["id"])          # 重复采纳幂等
        self.assertEqual(again["status"], "ACCEPTED")

    def test_protein_rule_after_strength_workout_plans_meal_and_allows_alternative(self):
        self._onboard()
        save_workout({"workout_type": "strength", "minutes": 45,
                        "sets": [{"exercise_name": "卧推", "weight_kg": 20, "reps": 6}]})
        card = decision_card.today_card(trigger="workout_saved")
        self.assertIsNotNone(card)
        self.assertEqual((card["rule_id"], card["action"]), ("R2", "plan_meal"))
        self.assertEqual(card["trigger"], "workout_saved")
        self.assertIn("蛋白", card["title"])
        self.assertTrue(card["evidence"])
        chosen = card["alternatives"][0]["recipe_id"] if card["alternatives"] else card["params"]["recipe_id"]
        result = decision_card.accept(card["id"], {"recipe_id": chosen})
        self.assertEqual(result["status"], "ACCEPTED")
        planned = [m for m in list_meals(today()) if m["status"] == "PLANNED"]
        self.assertEqual(len(planned), 1)
        self.assertEqual(planned[0]["source_type"], "decision_card")
        self.assertEqual(planned[0]["source_ref_id"], card["id"])
        self.assertEqual(planned[0]["meal_type"], "breakfast")
        self.assertGreater(sum(float(i["protein_g"]) for i in planned[0]["items"]), 0)
        self.assertTrue(result["verification"]["ok"])

    def test_accept_rejects_recipe_outside_card_candidates(self):
        self._onboard()
        save_workout({"workout_type": "strength", "minutes": 45,
                        "sets": [{"exercise_name": "深蹲", "weight_kg": 30, "reps": 8}]})
        card = decision_card.today_card()
        with self.assertRaises(Exception) as ctx:
            decision_card.accept(card["id"], {"recipe_id": "NOT-A-REAL-RECIPE"})
        self.assertEqual(getattr(ctx.exception, "code", None), "VALIDATION_ERROR")

    def _seed_recommendation_meal(self, day: str, recipe_id: str, status: str = "CONSUMED"):
        """直接落一条来源为推荐的餐食，用于构造"近 7 天重复吃同一道菜"的场景。"""
        session_id, item_id = new_id(), new_id()
        with transaction() as db:
            db.execute("""INSERT INTO recommendation_sessions(id,user_id,local_date,meal_type,
                context_snapshot_json,constraint_version,status) VALUES (?,?,?,?,?,?,'ACCEPTED')""",
                       (session_id, "local-user", day, "dinner", "{}", "rules-v1"))
            db.execute("""INSERT INTO recommendation_items(id,session_id,candidate_type,candidate_ref_id,
                title,nutrition_json,score,reason_json,modification_json,rank)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                       (item_id, session_id, "recipe", recipe_id, "测试菜", "{}", 1.0, "[]", "[]", 1))
        return create_meal({"local_date": day, "meal_type": "dinner", "status": status,
                            "source_type": "recommendation", "source_ref_id": item_id,
                            "note": "测试菜 ×1",
                            "items": [{"display_name": "测试菜", "amount": 100, "unit": "g", "kcal": 320}]})

    def test_repeat_rule_swaps_recipe_repeated_in_last_seven_days(self):
        from datetime import date, timedelta
        self._onboard()
        for offset in (1, 2, 3):
            day = (date.fromisoformat(today()) - timedelta(days=offset)).isoformat()
            self._seed_recommendation_meal(day, "r1", "CONSUMED")
        planned = self._seed_recommendation_meal(today(), "r1", "PLANNED")
        card = decision_card.today_card()
        self.assertIsNotNone(card)
        self.assertEqual((card["rule_id"], card["action"]), ("R3", "plan_meal"))
        self.assertEqual(card["params"]["replace_meal_id"], planned["id"])
        self.assertNotEqual(card["params"]["recipe_id"], "r1")
        self.assertIn("4 次", card["title"])
        result = decision_card.accept(card["id"])
        self.assertEqual(result["status"], "ACCEPTED")
        planned_after = [m for m in list_meals(today()) if m["status"] == "PLANNED"]
        self.assertEqual(len(planned_after), 1)
        self.assertNotEqual(planned_after[0]["id"], planned["id"])
        self.assertEqual(planned_after[0]["source_type"], "decision_card")

    def test_dismiss_and_daily_limit(self):
        self._onboard()
        target_kcal = float(day_summary(today())["target"]["kcal"])
        lunch = self._meal("lunch", round(target_kcal - 100, 1))
        self._meal("dinner", 420, status="PLANNED", note="测试晚餐 ×1")
        first = decision_card.today_card()
        self.assertEqual(first["rule_id"], "R1")
        dismissed = decision_card.dismiss(first["id"])
        self.assertEqual(dismissed["status"], "DISMISSED")
        from app.application.nutrition.service import delete_meal, get_meal
        delete_meal(lunch["id"], {"version": get_meal(lunch["id"])["version"]})   # 腾回预算
        save_workout({"workout_type": "strength", "minutes": 40,
                        "sets": [{"exercise_name": "卧推", "weight_kg": 20, "reps": 6}]})
        second = decision_card.today_card()
        self.assertIsNotNone(second)
        self.assertEqual(second["rule_id"], "R2")            # 同类不重复，命中下一条
        self.assertEqual(second["status"], "PENDING")
        self.assertEqual(decision_card.today_card()["id"], second["id"])   # 有待处理卡时直接返回
        decision_card.dismiss(second["id"])
        self.assertIsNone(decision_card.today_card())        # 当天已达上限 2 张

    def test_stale_planned_meal_expires_card(self):
        self._onboard()
        target_kcal = float(day_summary(today())["target"]["kcal"])
        self._meal("lunch", round(target_kcal - 100, 1))
        planned = self._meal("dinner", 420, status="PLANNED", note="测试晚餐 ×1")
        card = decision_card.today_card()
        from app.application.nutrition.service import delete_meal, get_meal
        delete_meal(planned["id"], {"version": get_meal(planned["id"])["version"]})
        with self.assertRaises(Exception) as ctx:
            decision_card.accept(card["id"])
        self.assertEqual(getattr(ctx.exception, "code", None), "CARD_STALE")
        with connect() as db:
            status = db.execute("SELECT status FROM decision_cards WHERE id=?", (card["id"],)).fetchone()[0]
        self.assertEqual(status, "EXPIRED")

    def test_rules_are_deterministic_on_empty_context(self):
        ctx = {"has_target": False, "target": {}, "intake_kcal": 0.0, "remaining_kcal": 0.0,
               "protein_g": 0.0, "carb_g": 0.0, "fat_g": 0.0, "water_ml": 0.0, "strength_kcal": 0.0,
               "workout_minutes": 0.0, "training_volume": 0.0, "planned": [], "recent": {},
               "candidates": [], "next_meal_type": "breakfast"}
        self.assertIsNone(decision_rules.evaluate(ctx))



    def test_service_supports_dependency_injection(self):
        from app.application.nutrition.nutrition_service import NutritionService
        from app.infrastructure.db.decision_card_repository import DecisionCardRepository
        self._onboard()
        save_workout({"workout_type": "strength", "minutes": 45,
                      "sets": [{"exercise_name": "卧推", "weight_kg": 20, "reps": 6}]})
        card = decision_card.DecisionCardService().today_card()
        self.assertEqual(card["rule_id"], "R2")

        class SpyRepository(DecisionCardRepository):
            def __init__(self):
                self.updates = 0

            def update(self, card):
                self.updates += 1
                super().update(card)

        class SpyNutrition(NutritionService):
            def __init__(self):
                self.created = 0

            def create_meal(self, data, idempotency_key=None):
                self.created += 1
                return super().create_meal(data, idempotency_key)

        repo, nut = SpyRepository(), SpyNutrition()
        service = decision_card.DecisionCardService(repository=repo, nutrition_service=nut)
        result = service.accept(card["id"])
        self.assertEqual(result["status"], "ACCEPTED")
        self.assertEqual((repo.updates, nut.created), (1, 1))


class OoStructureTest(unittest.TestCase):
    def test_decision_card_entity_behaviour(self):
        from app.domain.entities import DecisionCard
        card = DecisionCard(id="c1", local_date="2026-12-22", trigger="page_open", rule_id="R2",
                            status=DecisionCard.PENDING, action="plan_meal", title="t", reason="r",
                            params={"recipe_id": "r1", "meal_type": "dinner"},
                            alternatives=({"recipe_id": "r4"},), evidence=())
        self.assertTrue(card.allows_recipe("r1"))
        self.assertTrue(card.allows_recipe("r4"))
        self.assertFalse(card.allows_recipe("r9"))
        accepted = card.accepted("meal-1", "2026-12-22T00:00:00+00:00")
        self.assertEqual((accepted.status, accepted.applied_ref), (DecisionCard.ACCEPTED, "meal-1"))
        self.assertEqual(card.status, DecisionCard.PENDING)          # 不可变：原对象不变
        self.assertFalse(card.closed(DecisionCard.DISMISSED, "2026-12-22T00:00:01+00:00").is_pending)

    def test_meal_entry_entity_from_api(self):
        from app.domain.entities import MealEntry
        entry = MealEntry.from_api({"id": "m1", "meal_type": "dinner", "status": "PLANNED",
            "note": "鸡胸肉西兰花饭 ×1", "version": "3:0",
            "items": [{"display_name": "鸡胸肉", "grams": 150, "kcal": 247.5},
                      {"display_name": "米饭", "grams": 150, "kcal": 174.0}]}, recipe_id="r1")
        self.assertTrue(entry.is_planned)
        self.assertEqual(entry.title, "鸡胸肉西兰花饭")
        self.assertEqual(entry.total_kcal, 421.5)
        self.assertEqual(entry.recipe_id, "r1")

    def test_rules_are_polymorphic(self):
        from app.application.agent import decision_rules as rules
        self.assertTrue(all(isinstance(rule, rules.DecisionRule) for rule in rules.RULES))
        self.assertEqual([rule.rule_id for rule in rules.RULES], ["R4", "R1", "R2", "R3", "R5"])

        class Always(rules.DecisionRule):
            rule_id = "R9"
            priority = 9

            def evaluate(self, ctx):
                return {"rule_id": "R9", "priority": 9, "action": "noop", "title": "t",
                        "reason": "r", "evidence": [], "params": {}, "alternatives": []}

        self.assertEqual(rules.evaluate({}, rules=(Always(),))["rule_id"], "R9")

    def test_gateway_provider_implements_model_provider_interface(self):
        from app.infrastructure.agent.provider import GatewayProvider, ModelProvider
        provider = GatewayProvider()
        self.assertIsInstance(provider, ModelProvider)
        previous = os.environ.pop("NUTRIPULSE_AGENT_URL", None)
        try:
            self.assertFalse(provider.configured())
        finally:
            if previous is not None:
                os.environ["NUTRIPULSE_AGENT_URL"] = previous

class DecisionCardHttpTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous_db = os.environ.get("NUTRIPULSE_DB")
        self.previous_token = os.environ.get("NUTRIPULSE_API_TOKEN")
        os.environ["NUTRIPULSE_DB"] = str(Path(self.temp.name) / "cards-http.sqlite3")
        os.environ["NUTRIPULSE_API_TOKEN"] = "test-token"
        migrate()
        seed()
        confirm_nutrition_scope("1998-05-01")
        self.server = NutriPulseServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        if self.previous_db is None:
            os.environ.pop("NUTRIPULSE_DB", None)
        else:
            os.environ["NUTRIPULSE_DB"] = self.previous_db
        if self.previous_token is None:
            os.environ.pop("NUTRIPULSE_API_TOKEN", None)
        else:
            os.environ["NUTRIPULSE_API_TOKEN"] = self.previous_token
        self.temp.cleanup()

    def call(self, method, path, body=None, authenticated=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if authenticated:
            headers["Authorization"] = "Bearer test-token"
        conn.request(method, "/api/v1" + path, json.dumps(body).encode() if body is not None else None, headers)
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def test_http_requires_auth_and_returns_null_without_rules(self):
        self.assertEqual(self.call("GET", "/decision-cards/today", authenticated=False)[0], 401)
        status, payload = self.call("GET", "/decision-cards/today")
        self.assertEqual(status, 200)
        self.assertIsNone(payload["data"])

    def test_http_card_lifecycle(self):
        update_profile({"version": get_profile()["profile"]["version"], "display_name": "测试",
                        "birth_date": "1998-05-01", "formula_sex": "male", "height_cm": 178,
                        "activity_level": "light"})
        add_measurement({"version": get_profile()["measurements_version"], "weight_kg": 72.5})
        set_goal({"goal_type": "fat_loss",
                  "preview_fingerprint": preview_goal({"goal_type": "fat_loss"})["input_fingerprint"]})
        target_kcal = float(day_summary(today())["target"]["kcal"])
        create_meal({"meal_type": "lunch", "items": [
            {"display_name": "测试餐", "amount": 100, "unit": "g", "kcal": round(target_kcal - 100, 1)}]})
        planned = create_meal({"meal_type": "dinner", "status": "PLANNED", "note": "测试晚餐 ×1",
                               "items": [{"display_name": "测试晚餐", "amount": 100, "unit": "g", "kcal": 420}]})
        status, payload = self.call("GET", "/decision-cards/today?trigger=page_open")
        self.assertEqual(status, 200)
        card = payload["data"]
        self.assertEqual(card["rule_id"], "R1")
        status, payload = self.call("POST", f"/decision-cards/{card['id']}/accept", {})
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["status"], "ACCEPTED")
        self.assertEqual(payload["data"]["applied"], planned["id"])
        status, payload = self.call("POST", f"/decision-cards/{card['id']}/dismiss", {})
        self.assertEqual(payload["data"]["status"], "ACCEPTED")
        self.assertEqual(self.call("POST", "/decision-cards/" + "0" * 32 + "/accept", {})[0], 404)


if __name__ == "__main__":
    unittest.main()
