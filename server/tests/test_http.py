import base64
import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app.api.http import Handler, NutriPulseServer
from app.infrastructure.auth.pairing import PairingManager
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.application.profile.service import update_profile, add_measurement, set_goal, get_profile, preview_goal
from tests.profile_fixture import save_preferences as set_preferences
from app.shared.util import today, new_id
from tests.workout_fixture import prepare_workout
from tests.image_fixture import encoded_jpeg
from tests.profile_fixture import confirm_nutrition_scope
from tests.device_fixture import source_origin as device_source_origin


class HttpBlackBoxTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous_db = os.environ.get("NUTRIPULSE_DB")
        self.previous_token = os.environ.get("NUTRIPULSE_API_TOKEN")
        os.environ["NUTRIPULSE_DB"] = str(Path(self.temp.name) / "http.sqlite3")
        os.environ["NUTRIPULSE_API_TOKEN"] = "test-token"
        migrate()
        seed()
        # These existing gateway fixtures represent an explicitly opted-in user.
        confirm_nutrition_scope('1998-05-01')
        with connect() as db:
            db.execute('UPDATE privacy_settings SET agent_sharing_enabled=1')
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

    def call(self, method, path, body=None, authenticated=True, extra_headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if authenticated:
            headers["Authorization"] = "Bearer test-token"
        if extra_headers:
            headers.update(extra_headers)
        conn.request(method, "/api/v1" + path, json.dumps(body).encode() if body is not None else None, headers)
        response = conn.getresponse()
        status = response.status
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return status, payload

    def workout(self, body, *, authenticated=True, extra_headers=None):
        headers = {'Idempotency-Key': new_id()} | (extra_headers or {})
        return self.call('POST', '/workouts', prepare_workout(body),
                         authenticated=authenticated, extra_headers=headers)

    def test_body_sync_http_authentication_atomic_page_and_frozen_receipt(self):
        from app.application.fitness.body_sync import PERMISSIONS
        connection = self.call('POST', '/devices', {'provider': 'health_connect', 'scopes': list(PERMISSIONS.values())})[1]['data']['id']
        route = f'/devices/{connection}'
        self.assertEqual(self.call('GET', route + '/body-sync', authenticated=False)[0], 401)
        state = self.call('GET', route + '/body-sync')[1]['data']['items'][0]
        cursor = {'phase': 'CHANGES', 'changes_token': 'base', 'page_token': None, 'run_id': 'a' * 32,
                  'start_at': '2019-01-01T00:00:00Z', 'end_at': '2021-01-01T00:00:00Z', 'history_mode': 'recent'}
        sample = {'external_id': 'hc-weight-http', 'sample_type': 'body_weight', 'start_at': '2020-01-01T00:00:00Z',
                  'local_date': '2020-01-01', 'value': 70, 'source_metadata': device_source_origin(record='http')}
        body = {'samples': [sample], 'sync_page': {'record_type': 'body_weight', 'version': state['version'],
                'before_cursor': None, 'after_cursor': cursor, 'complete': False}}
        headers = {'Idempotency-Key': new_id()}
        self.assertEqual(self.call('POST', route + '/samples', body, authenticated=False, extra_headers=headers)[0], 401)
        self.assertEqual(self.call('POST', route + '/samples', body)[0], 400)
        bad = body | {'samples': [sample, sample | {'external_id': 'hc-weight-bad', 'value': True}]}
        self.assertEqual(self.call('POST', route + '/samples', bad, extra_headers=headers)[0], 400)
        self.assertEqual(self.call('GET', route + '/body-sync')[1]['data']['items'][0], state)
        first = self.call('POST', route + '/samples', body, extra_headers=headers)
        self.assertEqual(first[0], 201)
        repeated = self.call('POST', route + '/samples', body, extra_headers=headers)
        self.assertEqual((repeated[0], repeated[1]['data']), (first[0], first[1]['data']))
        self.assertNotEqual(repeated[1]['request_id'], first[1]['request_id'])
        self.assertEqual(self.call('POST', route + '/samples', body, extra_headers={'Idempotency-Key': new_id()})[0], 409)

    def test_body_sync_http_reset_requires_auth_and_preserves_history(self):
        from app.application.fitness.body_sync import PERMISSIONS
        connection = self.call('POST', '/devices', {'provider': 'health_connect', 'scopes': list(PERMISSIONS.values())})[1]['data']['id']
        route = f'/devices/{connection}'
        state = self.call('GET', route + '/body-sync')[1]['data']['items'][0]
        body = {'record_type': 'body_weight', 'version': state['version']}
        headers = {'Idempotency-Key': new_id()}
        self.assertEqual(self.call('POST', route + '/body-sync/reset', body, authenticated=False, extra_headers=headers)[0], 401)
        self.assertEqual(self.call('POST', route + '/body-sync/reset', body)[0], 400)
        first = self.call('POST', route + '/body-sync/reset', body, extra_headers=headers)
        self.assertEqual(first[0], 200)
        repeated = self.call('POST', route + '/body-sync/reset', body, extra_headers=headers)
        self.assertEqual((repeated[0], repeated[1]['data']), (first[0], first[1]['data']))
        self.assertIsNone(self.call('GET', route + '/body-sync')[1]['data']['items'][0]['cursor'])

    def test_workout_request_http_rejects_changed_content_and_erased_request(self):
        self.assertEqual(self.call('GET', '/workouts/context', authenticated=False)[0], 401)
        version = self.call('GET', '/workouts/context')[1]['data']['version']
        body = {'version': version, 'local_date': today(), 'workout_type': 'walking', 'minutes': 10, 'kcal': 100}
        key = {'Idempotency-Key': 'http-workout-contract'}
        self.assertEqual(self.call('POST', '/workouts', body)[0], 400)
        self.assertEqual(self.call('POST', '/workouts', body | {'version': None}, extra_headers=key)[0], 400)
        first = self.call('POST', '/workouts', body, extra_headers=key)
        self.assertEqual(first[0], 201)
        retry = self.call('POST', '/workouts', body, extra_headers=key)
        self.assertEqual(retry[1]['data']['id'], first[1]['data']['id'])
        status, changed = self.call('POST', '/workouts', body | {'kcal': 999}, extra_headers=key)
        self.assertEqual((status, changed['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('POST', '/privacy/delete', {'category': 'fitness', 'confirmation_phrase': 'DELETE_FITNESS'})[0], 200)
        status, erased = self.call('POST', '/workouts', body, extra_headers=key)
        self.assertEqual((status, erased['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('GET', '/workouts')[1]['data'], [])

    def test_workout_http_checks_the_prescription_seen_by_the_client(self):
        self.call('POST', '/training-plans/PLAN-03/enroll', {'start_date': today()})
        session = self.call('GET', '/training-plans/active')[1]['data']['today_session']
        body = {'version': self.call('GET', '/workouts/context')[1]['data']['version'],
                'local_date': today(), 'workout_type': 'strength', 'minutes': 30, 'kcal': 100,
                'plan_session_id': session['id'], 'session_version': session['session_version'],
                'sets': [{'exercise_name': '卧推', 'reps': 8}]}
        status, changed = self.call('POST', f"/training-plans/active/sessions/{session['id']}/replace",
                                   {'index': 0, 'replacement': '卧推 5×10', 'reason': '合成测试调整'})
        self.assertEqual(status, 200)
        key = {'Idempotency-Key': 'http-prescription'}
        status, stale = self.call('POST', '/workouts', body, extra_headers=key)
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        body['session_version'] = changed['data']['session_version']
        self.assertEqual(self.call('POST', '/workouts', body, extra_headers=key)[0], 201)

    def test_workout_http_does_not_estimate_from_default_weight(self):
        body = {'workout_type': 'walking', 'minutes': 10}
        self.assertEqual(self.call('POST', '/workouts/estimate', body)[0], 400)
        body['version'] = self.call('GET', '/workouts/context')[1]['data']['version']
        self.assertEqual(self.call('POST', '/workouts', body, extra_headers={'Idempotency-Key': 'no-weight'})[0], 400)
        body['kcal'] = 80
        status, saved = self.call('POST', '/workouts', body, extra_headers={'Idempotency-Key': 'manual-no-weight'})
        self.assertEqual(status, 201)
        self.assertIsNone(saved['data']['calculation_inputs'])

    def test_profile_field_reviews_are_authenticated_versioned_and_read_only(self):
        self.assertEqual(self.call('GET', '/profile/fields', authenticated=False)[0], 401)
        self.assertEqual(self.call('GET', '/profile/fields/history?field=profile.birth_date', authenticated=False)[0], 401)
        state = self.call('GET', '/profile/fields')[1]['data']
        field = next(row for row in state['items'] if row['field'] == 'profile.birth_date')
        body = {'version': state['version'], 'field': field['field'],
                'field_version': field['metadata']['version'], 'action': 'review'}
        before = get_profile()
        self.assertEqual(self.call('POST', '/profile/fields/review', body, authenticated=False)[0], 401)
        self.assertEqual(self.call('POST', '/profile/fields/review', body | {'value': '1900-01-01'})[0], 400)
        status, reviewed = self.call('POST', '/profile/fields/review', body)
        self.assertEqual(status, 200)
        actual = next(row for row in reviewed['data']['items'] if row['field'] == field['field'])
        self.assertEqual(actual['value'], field['value'])
        self.assertEqual(actual['metadata']['verification'], 'user_reviewed')
        self.assertNotEqual(actual['metadata']['version'], field['metadata']['version'])
        self.assertEqual(self.call('POST', '/profile/fields/review', body)[0], 409)
        self.assertEqual(get_profile()['profile'], before['profile'])
        self.assertEqual(get_profile()['target'], before['target'])

    def test_profile_field_history_and_erasure_do_not_retain_old_reviews(self):
        state = self.call('GET', '/profile/fields')[1]['data']
        field = next(row for row in state['items'] if row['field'] == 'profile.birth_date')
        body = {'version': state['version'], 'field': field['field'],
                'field_version': field['metadata']['version'], 'action': 'review'}
        history_url = '/profile/fields/history?field=profile.birth_date&limit=1&offset=0'
        original = self.call('GET', history_url)[1]['data']
        self.assertEqual(self.call('POST', '/profile/fields/review', body)[0], 200)
        history = self.call('GET', history_url)[1]['data']
        self.assertEqual(len(history['items']), 1)
        self.assertEqual(history['total'], original['total'] + 1)
        self.assertNotEqual(history['version'], original['version'])
        self.assertEqual(history['items'][0]['event_type'], 'review')
        self.assertEqual(self.call('GET', history_url.replace('offset=0', 'offset=-1'))[0], 400)
        exported = self.call('GET', '/privacy/export?category=profile')[1]['data']
        self.assertTrue(exported['tables']['profile_field_events'])
        self.assertEqual(self.call('POST', '/privacy/delete', {
            'category': 'profile', 'confirmation_phrase': 'DELETE_PROFILE'})[0], 200)
        self.assertEqual(self.call('POST', '/profile/fields/review', body)[0], 409)
        erased = self.call('GET', history_url)[1]['data']
        self.assertFalse(any(row['event_type'] == 'review' for row in erased['items']))
        self.assertIsNone(erased['items'][0]['value'])

    def report(self, body, authenticated=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        headers = {"Content-Type": "application/json", "Accept": "application/pdf"}
        if authenticated:
            headers["Authorization"] = "Bearer test-token"
        conn.request("POST", "/api/v1/reports", json.dumps(body).encode("utf-8"), headers)
        response = conn.getresponse()
        status, content_type, cache_control = response.status, response.getheader("Content-Type"), response.getheader("Cache-Control")
        payload = response.read()
        conn.close()
        return status, content_type, cache_control, payload

    def test_diagnostic_logs_require_auth_and_exclude_health_inputs(self):
        self.assertEqual(self.call("GET", "/diagnostics/logs", authenticated=False)[0], 401)
        self.assertEqual(self.call("GET", "/meals/private-id?access_token=private-token")[0], 404)
        with patch("app.api.http.profile.get_profile", side_effect=ValueError("private-health-value")):
            with self.assertLogs("app.shared.observability", level="ERROR") as captured:
                status, failure = self.call("GET", "/profile")
        self.assertEqual(status, 500)
        self.assertEqual(failure["code"], "INTERNAL_ERROR")
        diagnostic_output = "\n".join(captured.output)
        self.assertIn(failure["request_id"], diagnostic_output)
        self.assertIn("ValueError", diagnostic_output)
        self.assertIn("http.py", diagnostic_output)
        status, response = self.call("GET", "/diagnostics/logs?limit=10")
        self.assertEqual(status, 200)
        events = response["data"]["events"]
        self.assertTrue(any(event["request_id"] == failure["request_id"] and
                            event["status"] == 500 and event["module"] == "profile" and
                            event["exception_type"] == "ValueError" for event in events))
        exported = json.dumps(events)
        for secret in ("private-id", "private-token", "private-health-value", "test-token"):
            self.assertNotIn(secret, exported)
            self.assertNotIn(secret, diagnostic_output)
            self.assertNotIn(secret, json.dumps(failure))
        self.assertEqual(self.call("GET", "/diagnostics/logs?limit=0")[0], 400)
        self.assertEqual(self.call("GET", "/diagnostics/logs?limit=nan")[0], 400)

    def test_pairing_issues_short_lived_device_token_without_admin_access(self):
        self.server.pairing = PairingManager()
        code = self.server.pairing.issue_code()["code"]
        status, paired = self.call("POST", "/auth/pair", {"code": code}, authenticated=False)
        self.assertEqual(status, 201)
        device_token = paired["data"]["access_token"]
        headers = {"Authorization": f"Bearer {device_token}"}
        self.assertEqual(self.call("GET", "/profile", authenticated=False,
                                   extra_headers=headers)[0], 200)
        self.assertEqual(self.call("POST", "/auth/pair-code", {}, authenticated=False,
                                   extra_headers=headers)[0], 401)
        self.assertEqual(self.call("POST", "/auth/pair", {"code": code}, authenticated=False)[0], 410)
        new_code = self.call("POST", "/auth/pair-code", {})[1]["data"]["code"]
        self.assertNotEqual(code, new_code)
        status, logs = self.call("GET", "/diagnostics/logs")
        self.assertEqual(status, 200)
        exported = json.dumps(logs["data"])
        self.assertNotIn(code, exported)
        self.assertNotIn(device_token, exported)
        second_token = self.call("POST", "/auth/pair", {"code": new_code},
                                 authenticated=False)[1]["data"]["access_token"]
        self.assertEqual(self.call("POST", "/privacy/delete", {"category": "all",
            "confirmation_phrase": "DELETE_ALL"}, authenticated=False,
            extra_headers={"Authorization": f"Bearer {second_token}"})[0], 200)
        self.assertEqual(self.call("GET", "/profile", authenticated=False,
            extra_headers={"Authorization": f"Bearer {second_token}"})[0], 401)

    def test_training_plan_catalog_http_exposes_versioned_guidance(self):
        status, result = self.call("GET", "/training-plans")
        self.assertEqual(status, 200)
        plans = result["data"]
        self.assertEqual(len(plans), 6)
        for plan in plans:
            self.assertEqual(plan["version"], 2)
            self.assertTrue(plan["warmup"])
            self.assertTrue(plan["cooldown"])
            self.assertTrue(plan["contraindications"])
            self.assertTrue(plan["completion_rule"])
            self.assertGreaterEqual(len(plan["alternatives"]), 3)
        self.assertEqual(len(json.loads(plans[0]["days"][0]["session_template_json"])), 5)

    def test_timed_strength_set_http_keeps_seconds_separate_from_reps(self):
        status, response = self.workout({"workout_type": "strength",
            "minutes": 15, 'kcal': 100, "sets": [{"exercise_name": "平板支撑", "set_no": 1,
                                      "reps": 0, "duration_sec": 25, "weight_kg": None}]})
        self.assertEqual(status, 201)
        self.assertEqual(response["data"]["sets"][0]["duration_sec"], 25)
        self.assertEqual(response["data"]["sets"][0]["reps"], 0)
        self.assertEqual(response["data"]["total_volume"], 0)
        self.assertEqual(self.workout({"workout_type": "strength",
            "minutes": 15, "sets": [{"exercise_name": "平板支撑", "set_no": 1,
                                      "reps": 20, "duration_sec": 25}]})[0], 400)

    def test_food_scan_http_retry_reuses_job_and_rejects_other_photo(self):
        photo = {"image_base64": encoded_jpeg("http-photo"),
                 "mime_type": "image/jpeg"}
        result = {"items": [{"name": "米饭", "estimated_grams": 100,
                             "kcal": 116, "carb_g": 25.9, "protein_g": 2.6,
                             "fat_g": 0.3, "confidence": 0.9}]}
        headers = {"Idempotency-Key": "http-scan-once"}
        with patch("app.application.nutrition.scan.invoke", return_value=result) as agent:
            first_status, first = self.call("POST", "/food-scans", photo, extra_headers=headers)
            retry_status, retry = self.call("POST", "/food-scans", photo, extra_headers=headers)
            self.assertEqual((first_status, retry_status), (201, 201))
            self.assertEqual(first["data"]["id"], retry["data"]["id"])
            self.assertEqual(retry["data"]["status"], "REVIEW_REQUIRED")
            self.assertEqual(agent.call_count, 1)
            another = dict(photo, image_base64=encoded_jpeg("different"))
            self.assertEqual(self.call("POST", "/food-scans", another, extra_headers=headers)[0], 409)
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM food_scan_jobs").fetchone()[0], 1)

    def test_food_scan_http_rejects_non_image_payload_before_agent(self):
        fake = {"image_base64": base64.b64encode(b"fake-jpeg" * 200).decode("ascii"),
                "mime_type": "image/jpeg"}
        with patch("app.application.nutrition.scan.invoke") as agent:
            status, response = self.call("POST", "/food-scans", fake)
            self.assertEqual(status, 400)
            self.assertEqual(response["code"], "VALIDATION_ERROR")
            agent.assert_not_called()
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM food_scan_jobs").fetchone()[0], 0)

    def test_food_scan_http_empty_review_never_reverts_to_agent_items(self):
        recognized = {"items": [{"name": "原识别食物", "estimated_grams": 100,
                                  "kcal": 100, "carb_g": 20, "protein_g": 3,
                                  "fat_g": 1, "confidence": 0.9}]}
        with patch("app.application.nutrition.scan.invoke", return_value=recognized):
            _, scan = self.call("POST", "/food-scans", {"image_base64": encoded_jpeg("empty-review"),
                                                       "mime_type": "image/jpeg"})
        scan_id = scan["data"]["id"]
        status, response = self.call("POST", f"/food-scans/{scan_id}/confirm",
                                     {"meal_type": "lunch", "items": []})
        self.assertEqual(status, 400)
        self.assertEqual(response["code"], "VALIDATION_ERROR")
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM meals WHERE source_ref_id=?",
                                        (scan_id,)).fetchone()[0], 0)
        status, confirmed = self.call("POST", f"/food-scans/{scan_id}/confirm",
                                      {"meal_type": "lunch", "items": [
                                          {"display_name": "用户保留食物", "amount": 50,
                                           "unit": "g", "grams": 50, "kcal": 80}]})
        self.assertEqual(status, 201)
        self.assertEqual(confirmed["data"]["items"][0]["display_name"], "用户保留食物")

    def test_chat_http_rejects_unpriced_plan_and_accepts_verified_recipe(self):
        update_profile({'version': get_profile()['profile']['version'], "display_name": "HTTP测试", "birth_date": "1998-05-01",
                        "formula_sex": "male", "height_cm": 178, "activity_level": "light"})
        add_measurement({'version': get_profile()['measurements_version'], "weight_kg": 72.5})
        set_goal({"goal_type": "fat_loss", "preview_fingerprint": preview_goal({"goal_type": "fat_loss"})["input_fingerprint"]})
        set_preferences({'version': get_profile()['preferences_version'], "allergies": [], "restrictions": [], "preferences": [],
                         "dining": {"max_cost_cny": 18, "max_cook_minutes": 20,
                                    "flavors": [], "preferred_scenario": "self_cook"}})
        _, session = self.call("POST", "/agent/chats", {})
        chat_id = session["data"]["id"]
        freeform = {"reply": "可以吃米饭", "proposal": {"meal_type": "dinner", "items": [
            {"name": "米饭", "grams": 100, "kcal": 116, "allergens": []}]}}
        with patch("app.application.recommendation.chat.invoke", return_value=freeform):
            status, rejected = self.call("POST", f"/agent/chats/{chat_id}/messages", {"content": "晚餐吃什么"})
        self.assertEqual(status, 409)
        self.assertEqual(rejected["code"], "HARD_CONSTRAINT_UNVERIFIED")
        _, recommendation = self.call("POST", "/recommendations/meals", {"meal_type": "dinner"})
        recipe_id = recommendation["data"]["items"][0]["candidate_ref_id"]
        with patch("app.application.recommendation.chat.invoke", return_value={
                "reply": "已选择可核算菜谱", "proposal": {"meal_type": "dinner", "recipe_id": recipe_id}}):
            status, result = self.call("POST", f"/agent/chats/{chat_id}/messages", {"content": "选择安全菜谱"})
        self.assertEqual(status, 201)
        self.assertEqual(result["data"]["proposal"]["recipe_id"], recipe_id)
        self.assertTrue(result["data"]["proposal"]["items"])
        self.assertEqual(self.call("POST", f"/agent/chats/{chat_id}/accept", {})[0], 201)
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM meals WHERE source_type='chat_agent' AND source_ref_id=?",
                                        (chat_id,)).fetchone()[0], 1)

    def test_recommendation_feedback_http_changes_later_score_without_banning_recipe(self):
        _, first = self.call("POST", "/recommendations/meals",
                             {"meal_type": "dinner", "scenario": "takeout"})
        selected = first["data"]["items"][0]
        score_context = json.loads(first["data"]["session"]["context_snapshot_json"])
        self.assertTrue(score_context["ranking_version"].startswith("recommend-v4-preferences-"))
        self.assertEqual(set(score_context["score_components"][selected["candidate_ref_id"]]),
                         set(score_context["scoring_weights"]))
        item_id, recipe_id = selected["id"], selected["candidate_ref_id"]
        self.assertEqual(self.call("POST", f"/recommendations/{item_id}/feedback",
                                   {"feedback_type": "UNKNOWN"})[0], 400)
        status, stored = self.call("POST", f"/recommendations/{item_id}/feedback",
                                   {"feedback_type": "DISLIKE"})
        self.assertEqual(status, 200)
        self.assertEqual(stored["data"]["recipe_id"], recipe_id)
        _, second = self.call("POST", "/recommendations/meals",
                              {"meal_type": "dinner", "scenario": "takeout"})
        changed = next(item for item in second["data"]["items"]
                       if item["candidate_ref_id"] == recipe_id)
        self.assertLess(changed["score"], selected["score"])
        self.assertEqual(changed["feedback_type"], "DISLIKE")
        status, _ = self.call("POST", f"/recommendations/{item_id}/feedback",
                              {"feedback_type": "CLEAR"})
        self.assertEqual(status, 200)
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recommendation_feedback").fetchone()[0], 0)

    def test_blind_box_http_returns_one_draw_and_can_change_to_another(self):
        payload = {"meal_type": "dinner", "scenario": "self_cook", "shuffle": True}
        status, first = self.call("POST", "/recommendations/meals", payload)
        self.assertEqual(status, 201)
        self.assertEqual(len(first["data"]["items"]), 1)
        original = first["data"]["items"][0]["candidate_ref_id"]
        first_pool = json.loads(first["data"]["session"]["context_snapshot_json"])["blind_box"]
        self.assertEqual(first_pool["drawn_recipe_id"], original)
        status, second = self.call("POST", "/recommendations/meals",
                                   dict(payload, avoid_recipe_id=original))
        self.assertEqual(status, 201)
        self.assertEqual(len(second["data"]["items"]), 1)
        self.assertNotEqual(second["data"]["items"][0]["candidate_ref_id"], original)
        second_pool = json.loads(second["data"]["session"]["context_snapshot_json"])["blind_box"]
        self.assertEqual(second_pool["pool_version"], first_pool["pool_version"])

    def test_recipe_http_exposes_preview_only_substitutions(self):
        status, result = self.call("GET", "/recipes/r1")
        self.assertEqual(status, 200)
        options = result["data"]["substitutions"]
        self.assertTrue(options)
        self.assertTrue(all(option["grams_per_serving"] > 0 and
                            option["nutrition_per_serving_if_used"]["kcal"] > 0
                            for option in options))
        self.assertEqual(self.call("GET", "/recipes/unknown")[0], 404)

    def test_recommendation_accept_retry_uses_actual_meal_state(self):
        _, result = self.call("POST", "/recommendations/meals", {"scenario": "self_cook"})
        item_id = result["data"]["items"][0]["id"]
        _, planned = self.call("POST", f"/recommendations/{item_id}/accept", {})
        meal_id = planned["data"]["meal_id"]
        self.assertEqual(self.call("POST", f"/meals/{meal_id}",
                                   {"status": "CONSUMED", 'version': self.call('GET', f'/meals/{meal_id}')[1]['data']['version']})[0], 200)
        _, repeated = self.call("POST", f"/recommendations/{item_id}/accept", {})
        self.assertEqual(repeated["data"], {"meal_id": meal_id, "status": "CONSUMED"})
        version = self.call('GET', f'/meals/{meal_id}')[1]['data']['version']
        self.assertEqual(self.call("DELETE", f"/meals/{meal_id}", {'version': version})[0], 200)
        self.assertEqual(self.call("DELETE", f"/meals/{meal_id}", {'version': version})[0], 200)
        status, removed = self.call("POST", f"/recommendations/{item_id}/accept", {})
        self.assertEqual((status, removed["code"]), (409, "ALREADY_REMOVED"))

    def test_meal_http_edits_deletes_and_undo_require_the_read_version(self):
        _, envelope = self.call('POST', '/meals', {'meal_type': 'lunch', 'items': [
            {'display_name': 'original', 'amount': 100, 'unit': 'g', 'kcal': 100}]})
        meal = envelope['data']
        path = f"/meals/{meal['id']}"
        self.assertEqual(self.call('PATCH', path, {'note': 'missing version'})[0], 400)
        for fields in ({'status': []}, {'meal_type': {}}, {'note': ['bad']}):
            self.assertEqual(self.call('PATCH', path, {'version': meal['version'], **fields})[0], 400)
        status, edited = self.call('PATCH', path, {'version': meal['version'], 'note': 'latest'})
        self.assertEqual(status, 200)
        for method in ('POST', 'PATCH', 'DELETE'):
            status, error = self.call(method, path, {'version': meal['version'], 'note': 'stale'})
            self.assertEqual((status, error['code']), (409, 'VERSION_CONFLICT'))
        _, deleted = self.call('DELETE', path, {'version': edited['data']['version']})
        self.assertEqual(self.call('GET', path)[0], 404)
        self.assertEqual(self.call('POST', path + '/restore', {})[0], 400)
        status, restored = self.call('POST', path + '/restore', {'version': deleted['data']['version']})
        self.assertEqual(status, 200)
        self.assertEqual(restored['data']['note'], 'latest')
        self.assertNotEqual(restored['data']['version'], edited['data']['version'])

    def test_meal_operation_audits_use_server_request_ids_and_are_exported(self):
        _, envelope = self.call('POST', '/meals', {'meal_type': 'lunch', 'items': [
            {'display_name': 'Synthetic audit meal', 'amount': 1, 'unit': '份', 'kcal': 100}]})
        meal = envelope['data']
        path = f"/meals/{meal['id']}"
        self.assertEqual(self.call('PATCH', path, {'version': meal['version'], 'note': 'forbidden'}, authenticated=False)[0], 401)
        _, edited = self.call('PATCH', path, {'version': meal['version'], 'note': 'edited', 'request_id': 'client-spoof'})
        _, deleted = self.call('DELETE', path, {'version': edited['data']['version']})
        self.call('DELETE', path, {'version': edited['data']['version']})
        _, restored = self.call('POST', path + '/restore', {'version': deleted['data']['version']})
        status, exported = self.call('GET', '/privacy/export?category=diet')
        self.assertEqual(status, 200)
        rows = exported['data']['tables']['audit_logs']
        self.assertEqual([row['action'] for row in rows], ['meal.updated', 'meal.deleted', 'meal.restored'])
        self.assertEqual([row['request_id'] for row in rows], [edited['request_id'], deleted['request_id'], restored['request_id']])
        self.assertTrue(all(row['entity_id'] == meal['id'] and row['before_hash'] != row['after_hash'] for row in rows))

    def test_water_http_correction_conflicts_after_addition_and_even_empty_day_erasure(self):
        path = f'/water-logs/days/{today()}'
        _, initial = self.call('GET', path)
        original = initial['data']
        self.call('POST', '/water-logs', {'amount_ml': 300})
        status, stale = self.call('PUT', path, {'version': original['version'], 'total_ml': 100})
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        _, latest = self.call('GET', path)
        self.assertEqual(latest['data']['total_ml'], 300)
        summary = self.call('GET', f'/nutrition/days/{today()}')[1]['data']['summary']
        self.assertEqual(summary['water_version'], latest['data']['version'])
        self.call('POST', '/privacy/delete', {'category': 'diet', 'confirmation_phrase': 'DELETE_DIET'})
        empty = self.call('GET', path)[1]['data']
        self.assertNotEqual(empty['version'], original['version'])
        status, error = self.call('PUT', path, {'version': original['version'], 'total_ml': 800})
        self.assertEqual((status, error['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('GET', path)[1]['data']['total_ml'], 0)

    def test_workout_estimate_http_matches_saved_calories(self):
        add_measurement({'version': get_profile()['measurements_version'], 'weight_kg': 65})
        request = {"workout_type": "cycling", "intensity": "low", "minutes": 30}
        status, preview = self.call("POST", "/workouts/estimate", request)
        self.assertEqual(status, 200)
        self.assertEqual(preview["data"]["weight_source"], "measurement")
        self.assertEqual(preview["data"]["met_value"], 4.0)
        saved_status, saved = self.workout(request)
        self.assertEqual(saved_status, 201)
        self.assertEqual(saved["data"]["kcal"], preview["data"]["kcal"])
        self.assertEqual(saved["data"]["calculation_version"], "met-demo-v1")
        self.assertEqual(self.call("POST", "/workouts/estimate",
                                   dict(request, intensity="extreme"))[0], 400)

    def test_workout_recovery_http_is_grounded_and_authenticated(self):
        status, saved = self.workout({"workout_type": "strength",
            "minutes": 35, 'kcal': 100, "sets": [{"exercise_name": "深蹲", "weight_kg": 30,
                                      "reps": 8, "completed": True}]})
        self.assertEqual(status, 201)
        path = f"/workouts/{saved['data']['id']}/recovery"
        self.assertEqual(self.call("GET", path, authenticated=False)[0], 401)
        status, result = self.call("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual(result["data"]["summary"]["training_volume_kg"], 240)
        self.assertEqual(result["data"]["evidence"]["workout_id"], saved["data"]["id"])
        self.assertEqual(result["data"]["source"], "rules-v1")
        self.assertEqual(self.call("GET", "/workouts/" + "0" * 32 + "/recovery")[0], 404)

    def test_bodyweight_workout_http_keeps_null_load(self):
        status, result = self.workout({"workout_type": "strength", "minutes": 20, 'kcal': 100,
            "sets": [{"exercise_name": "俯卧撑", "set_no": 1,
                      "weight_kg": None, "reps": 12, "completed": True}]})
        self.assertEqual(status, 201)
        self.assertIsNone(result["data"]["sets"][0]["weight_kg"])
        self.assertEqual(result["data"]["sets"][0]["volume"], 0)
        self.assertEqual(result["data"]["total_volume"], 0)

    def test_device_conflict_http_can_be_reviewed_and_resolved(self):
        day = today()
        def at(hour: int, minute: int = 0) -> str:
            return datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}:00+08:00").astimezone(
                timezone.utc).isoformat(timespec="seconds")
        workout = {"local_date": day, "workout_type": "walking", "minutes": 60,
                   "kcal": 80, "start_at": at(10), "end_at": at(11)}
        self.assertEqual(self.workout(workout)[0], 201)
        connected = self.call("POST", "/devices", {"provider": "manual_device_import"})[1]
        device_id = connected["data"]["id"]
        imported = self.call("POST", f"/devices/{device_id}/samples", {"samples": [{
            "external_id": "http-timed", "sample_type": "active_energy", "local_date": day,
            "value": 100, "start_at": at(10, 30), "end_at": at(11, 30)}]})
        self.assertEqual(imported[0], 201)
        self.assertEqual(imported[1]["data"]["pending_conflicts"], 1)
        status, listed = self.call("GET", f"/devices/conflicts?date={day}")
        self.assertEqual(status, 200)
        conflict_id = listed["data"][0]["id"]
        self.assertEqual(self.call("GET", "/devices/conflicts", authenticated=False)[0], 401)
        self.assertEqual(self.call("POST", f"/devices/conflicts/{conflict_id}/resolve",
                                   {"resolution": "KEEP_MANUAL"})[0], 200)
        self.assertEqual(self.call("GET", f"/analytics/days?date={day}")[1]["data"]
                         ["energy"]["activity_kcal"], 130)
        self.assertEqual(self.call("GET", f"/devices/conflicts?date={day}")[1]["data"], [])
        self.assertEqual(self.call("GET", f"/devices/conflicts?date={day}&status=all")[1]
                         ["data"][0]["resolution"], "KEEP_MANUAL")

    def test_device_revoke_http_can_keep_or_delete_history(self):
        day = today()
        status, connected = self.call("POST", "/devices", {"provider": "manual_device_import"})
        self.assertEqual(status, 201)
        device_id = connected["data"]["id"]
        sample = {"external_id": "revoke-http-1", "sample_type": "active_energy",
                  "local_date": day, "value": 135}
        self.assertEqual(self.call("POST", f"/devices/{device_id}/samples",
                                   {"samples": [sample]})[0], 201)
        status, listed = self.call("GET", "/devices")
        self.assertEqual(status, 200)
        self.assertEqual(listed["data"][0]["sample_count"], 1)
        self.assertEqual(self.call("DELETE", f"/devices/{device_id}", authenticated=False)[0], 401)
        self.assertEqual(self.call("DELETE", f"/devices/{device_id}?delete_history=yes")[0], 400)
        status, retained = self.call("DELETE", f"/devices/{device_id}")
        self.assertEqual(status, 200)
        self.assertTrue(retained["data"]["history_retained"])
        self.assertEqual(retained["data"]["removed_samples"], 0)
        self.assertEqual(self.call("GET", "/devices")[1]["data"][0]["sample_count"], 1)
        self.assertEqual(self.call("GET", f"/analytics/days?date={day}")[1]["data"]
                         ["energy"]["activity_kcal"], 135)
        self.assertEqual(self.call("POST", f"/devices/{device_id}/samples",
                                   {"samples": [sample]})[0], 404)
        status, removed = self.call("DELETE", f"/devices/{device_id}?delete_history=true")
        self.assertEqual(status, 200)
        self.assertFalse(removed["data"]["history_retained"])
        self.assertEqual(removed["data"]["removed_samples"], 1)
        self.assertEqual(self.call("GET", "/devices")[1]["data"][0]["sample_count"], 0)
        self.assertEqual(self.call("GET", f"/analytics/days?date={day}")[1]["data"]
                         ["energy"]["activity_kcal"], 0)

    def test_articles_priority_visibility_and_source_filter(self):
        previous_rss = os.environ.get("NUTRIPULSE_RSS_URL")
        os.environ["NUTRIPULSE_RSS_URL"] = "https://feed.example.com/rss.xml"
        try:
            with connect() as db:
                for index, host in enumerate(("feed.example.com", "feed.example.com", "evil.example.org")):
                    db.execute("""INSERT INTO articles(id,source,source_url,title,summary,published_at,
                        expires_at,content_hash) VALUES (?,?,?,?,?,?,?,?)""",
                        (f"{index + 1:032x}", host, f"https://{host}/story-{index}",
                         f"Story {index}", "Summary", f"2026-10-0{index + 1} 00:00:00",
                         "2099-01-01 00:00:00", f"digest-{index}"))
                db.commit()
            status, payload = self.call("GET", "/articles")
            self.assertEqual(status, 200)
            self.assertEqual([row["title"] for row in payload["data"]], ["Story 1", "Story 0"])
            first_id = f"{1:032x}"
            status, payload = self.call("PATCH", f"/articles/{first_id}/moderation",
                                        {"status": "VISIBLE", "priority": 50})
            self.assertEqual(status, 200)
            self.assertEqual(payload["data"]["priority"], 50)
            self.assertEqual(self.call("GET", "/articles")[1]["data"][0]["title"], "Story 0")
            self.assertEqual(self.call("PATCH", f"/articles/{first_id}/moderation",
                                       {"status": "HIDDEN", "priority": 50})[0], 200)
            self.assertEqual([row["title"] for row in self.call("GET", "/articles")[1]["data"]],
                             ["Story 1"])
            self.assertEqual(self.call("PATCH", f"/articles/{first_id}/moderation",
                                       {"status": "VISIBLE", "priority": 101})[0], 400)
        finally:
            if previous_rss is None:
                os.environ.pop("NUTRIPULSE_RSS_URL", None)
            else:
                os.environ["NUTRIPULSE_RSS_URL"] = previous_rss

    def test_diagnosis_http_history_and_metadata(self):
        day = today()
        self.assertEqual(self.call("GET", f"/analytics/diagnostics?start={day}&end={day}")[1]
                         ["data"]["items"], [])
        first_status, first = self.call("POST", "/analytics/diagnostics", {"start": day, "end": day})
        second_status, second = self.call("POST", "/analytics/diagnostics", {"start": day, "end": day})
        self.assertEqual((first_status, second_status), (201, 201))
        self.assertEqual((first["data"]["version"], second["data"]["version"]), (1, 2))
        self.assertEqual(len(first["data"]["input_hash"]), 64)
        history = self.call("GET", f"/analytics/diagnostics?start={day}&end={day}")[1]["data"]["items"]
        self.assertEqual([entry["version"] for entry in history], [2, 1])
        self.assertEqual(history[0]["advice_details"][0]["evidence_refs"][0]["metric"], "target_days")
        self.assertEqual(self.call("GET", f"/analytics/diagnostics?start={day}&end={day}",
                                   authenticated=False)[0], 401)

    def test_http_retry_with_same_idempotency_key_does_not_duplicate_ledger(self):
        day = today()
        meal = {"local_date": day, "meal_type": "breakfast", "items": [
            {"display_name": "幂等早餐", "amount": 1, "unit": "份", "kcal": 180}]}
        key = {"Idempotency-Key": "http-breakfast-once"}
        first = self.call("POST", "/meals", meal, extra_headers=key)
        repeated = self.call("POST", "/meals", meal, extra_headers=key)
        self.assertEqual((first[0], repeated[0]), (201, 201))
        self.assertEqual(first[1]["data"]["id"], repeated[1]["data"]["id"])
        self.assertEqual(self.call("GET", f"/analytics/days?date={day}")[1]["data"]
                         ["energy"]["intake_kcal"], 180)
        workout = {"local_date": day, "workout_type": "walking", "minutes": 20, 'kcal': 100}
        key = {"Idempotency-Key": "http-workout-once"}
        first = self.workout(workout, extra_headers=key)
        repeated = self.workout(workout, extra_headers=key)
        self.assertEqual((first[0], repeated[0]), (201, 201))
        self.assertEqual(first[1]["data"]["id"], repeated[1]["data"]["id"])
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM meals").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workout_sessions").fetchone()[0], 1)

    def test_pdf_report_period_auth_and_no_cache(self):
        from app.application.analytics.report import period_bounds, report_snapshot
        self.assertEqual(period_bounds("week", "2026-10-03"), ("2026-09-27", "2026-10-03", "day"))
        self.assertEqual(period_bounds("month", "2026-10-03"), ("2026-10-01", "2026-10-03", "week"))
        self.assertEqual(self.report({"period": "day", "end": today()}, False)[0], 401)
        status, content_type, cache_control, payload = self.report({"period": "week", "end": today()})
        self.assertEqual((status, content_type, cache_control), (200, "application/pdf", "no-store"))
        self.assertTrue(payload.startswith(b"%PDF-"))
        self.assertGreater(len(payload), 10_000)
        snapshot = report_snapshot("week", today())
        self.assertIn("habits", snapshot)
        self.assertEqual(snapshot["habits"]["end"], snapshot["end"])
        self.assertEqual(snapshot["habits"]["start"], snapshot["start"])
        self.assertEqual(self.report({"period": "invalid", "end": today()})[0], 400)

    def test_auth_profile_meal_and_summary_contract(self):
        self.assertEqual(self.call("GET", "/profile", authenticated=False)[0], 401)
        self.assertEqual(self.call("GET", "/health", authenticated=False)[1]["data"]["status"], "ok")
        profile = {"version": self.call("GET", "/profile")[1]["data"]["profile"]["version"], "display_name": "黑盒用户", "birth_date": "1998-05-01", "formula_sex": "male",
                   "height_cm": 178, "activity_level": "light"}
        self.assertEqual(self.call("PUT", "/profile", profile)[0], 200)
        self.assertEqual(self.call("POST", "/measurements", {'version': get_profile()['measurements_version'], "weight_kg": 72.5})[0], 201)
        self.assertEqual(self.call("POST", "/goals", {"goal_type": "maintenance", "preview_fingerprint": self.call("POST", "/goals/preview", {"goal_type": "maintenance"})[1]["data"]["input_fingerprint"]})[0], 201)
        meal = {"local_date": today(), "meal_type": "lunch", "status": "PLANNED",
                "items": [{"display_name": "米饭", "amount": 100, "unit": "g", "kcal": 116}]}
        status, created = self.call("POST", "/meals", meal)
        self.assertEqual(status, 201)
        meal_id = created["data"]["id"]
        self.assertEqual(self.call("GET", f"/nutrition/days/{today()}")[1]["data"]["summary"]["energy"]["intake_kcal"], 0)
        self.assertEqual(self.call("POST", f"/meals/{meal_id}", {"status": "CONSUMED", "version": self.call("GET", f"/meals/{meal_id}")[1]["data"]["version"]})[0], 200)
        self.assertEqual(self.call("GET", f"/nutrition/days/{today()}")[1]["data"]["summary"]["energy"]["intake_kcal"], 116)

    def test_profile_and_training_http_writes_require_independent_versions(self):
        state = self.call('GET', '/profile')[1]['data']
        self.assertEqual(self.call('PUT', '/profile', {'display_name': 'missing version'})[0], 400)
        status, edited = self.call('PUT', '/profile', {'version': state['profile']['version'], 'display_name': 'new name'})
        self.assertEqual(status, 200)
        status, stale = self.call('PUT', '/profile', {'version': state['profile']['version'], 'display_name': 'old name'})
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('PUT', '/training-profile', {'version': state['training']['version'], 'days_per_week': 5})[0], 200)
        status, stale = self.call('PUT', '/training-profile', {'version': state['training']['version'], 'days_per_week': 6})
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('GET', '/profile')[1]['data']['profile']['display_name'], 'new name')
        self.assertNotEqual(edited['data']['profile']['version'], state['profile']['version'])

    def test_metabolism_http_preview_confirmation_and_target_lock_contract(self):
        update_profile({'version': get_profile()['profile']['version'], 'birth_date': '1998-01-01',
                        'formula_sex': 'male', 'height_cm': 175})
        add_measurement({'version': get_profile()['measurements_version'], 'weight_kg': 70})
        goal_preview = preview_goal({'goal_type': 'maintenance'})
        set_goal({'goal_type': 'maintenance', 'preview_fingerprint': goal_preview['input_fingerprint']})
        state = self.call('GET', '/profile')[1]['data']
        body = {'version': state['metabolism']['version'], 'target_eligibility': 'eligible', 'bmr_method': 'manual', 'manual_bmr_kcal': 1500.25,
                'activity_factor_override': 1.5, 'locked_fields': {'kcal': 1800.5, 'protein_g': 110.25, 'water_ml': 2600}}
        self.assertEqual(self.call('POST', '/metabolism/preview', body, authenticated=False)[0], 401)
        status, preview = self.call('POST', '/metabolism/preview', body)
        self.assertEqual(status, 200)
        self.assertEqual(self.call('GET', '/profile')[1]['data']['target']['id'], state['target']['id'])
        self.assertEqual(self.call('PUT', '/metabolism', body)[0], 400)
        status, changed = self.call('PUT', '/metabolism', body | {'preview_fingerprint': preview['data']['input_fingerprint']})
        self.assertEqual(status, 200)
        target = changed['data']['target']
        self.assertEqual((target['bmr_kcal'], target['kcal'], target['protein_g'], target['water_ml']), (1500.25, 1800.5, 110.25, 2600))
        self.assertEqual(target['locked_fields'], body['locked_fields'])
        status, stale = self.call('PUT', '/metabolism', body | {'preview_fingerprint': preview['data']['input_fingerprint']})
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))

    def test_metabolism_http_rejects_conflicting_or_non_numeric_locks_without_writing(self):
        state = self.call('GET', '/profile')[1]['data']
        body = {'version': state['metabolism']['version'], 'target_eligibility': 'eligible', 'bmr_method': 'mifflin', 'manual_bmr_kcal': None,
                'activity_factor_override': None, 'locked_fields': {}}
        for change in ({'locked_fields': {'water_ml': 12.5}}, {'locked_fields': {'kcal': 100, 'protein_g': 100}},
                       {'manual_bmr_kcal': '1600'}, {'bmr_method': 'manual'}):
            self.assertEqual(self.call('POST', '/metabolism/preview', body | change)[0], 400)
        self.assertEqual(self.call('GET', '/profile')[1]['data'], state)

    def test_excluded_scope_http_suspends_targets_and_blocks_automatic_meal_plans(self):
        settings = get_profile()['metabolism']
        body = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                              'activity_factor_override', 'locked_fields', 'target_eligibility')}
        body.update({'bmr_method': 'manual', 'manual_bmr_kcal': 1600})
        _, preview = self.call('POST', '/metabolism/preview', body)
        self.assertEqual(self.call('PUT', '/metabolism', body | {'preview_fingerprint': preview['data']['input_fingerprint']})[0], 200)
        _, goal = self.call('POST', '/goals/preview', {'goal_type': 'maintenance'})
        self.assertEqual(self.call('POST', '/goals', {'goal_type': 'maintenance', 'preview_fingerprint': goal['data']['input_fingerprint']})[0], 201)
        settings = get_profile()['metabolism']
        body = {key: settings[key] for key in body}
        body['target_eligibility'] = 'pregnancy_lactation'
        _, preview = self.call('POST', '/metabolism/preview', body)
        self.assertIsNone(preview['data']['proposed_target'])
        status, saved = self.call('PUT', '/metabolism', body | {'preview_fingerprint': preview['data']['input_fingerprint']})
        self.assertEqual(status, 200)
        self.assertIsNone(saved['data']['target'])
        self.assertFalse(self.call('GET', '/analytics/days?date=' + today())[1]['data']['has_target'])
        status, blocked = self.call('POST', '/recommendations/meals', {'meal_type': 'dinner'})
        self.assertEqual((status, blocked['code']), (409, 'TARGET_NOT_APPLICABLE'))

    def test_unknown_scope_http_cannot_activate_even_an_incomplete_goal(self):
        settings = get_profile()['metabolism']
        body = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                              'activity_factor_override', 'locked_fields', 'target_eligibility')}
        body['target_eligibility'] = 'unknown'
        _, preview = self.call('POST', '/metabolism/preview', body)
        self.assertEqual(self.call('PUT', '/metabolism', body | {'preview_fingerprint': preview['data']['input_fingerprint']})[0], 200)
        _, goal = self.call('POST', '/goals/preview', {'goal_type': 'maintenance'})
        self.assertFalse(goal['data']['can_activate'])
        self.assertEqual(self.call('POST', '/goals', {'goal_type': 'maintenance', 'preview_fingerprint': goal['data']['input_fingerprint']})[0], 400)
        self.assertIsNone(get_profile()['goal'])
        state = get_profile()
        update_profile({'version': state['profile']['version'], 'birth_date': None})
        settings = get_profile()['metabolism']
        body = {key: settings[key] for key in body}
        body.update({'target_eligibility': 'eligible', 'bmr_method': 'manual', 'manual_bmr_kcal': 1600})
        _, preview = self.call('POST', '/metabolism/preview', body)
        self.assertEqual(self.call('PUT', '/metabolism', body | {'preview_fingerprint': preview['data']['input_fingerprint']})[0], 200)
        _, goal = self.call('POST', '/goals/preview', {'goal_type': 'maintenance'})
        self.assertFalse(goal['data']['can_activate'])
        self.assertEqual(self.call('POST', '/goals', {'goal_type': 'maintenance', 'preview_fingerprint': goal['data']['input_fingerprint']})[0], 400)

    def test_preference_http_version_conflict_keeps_allergies_and_goals_require_preview(self):
        original = self.call('GET', '/profile')[1]['data']
        body = {'version': original['preferences_version'], 'allergies': ['milk'], 'restrictions': [], 'preferences': []}
        body['preview_fingerprint'] = self.call('POST', '/preferences/preview', body)[1]['data']['input_fingerprint']
        status, changed = self.call('PUT', '/preferences', body)
        self.assertEqual(status, 200)
        status, stale = self.call('PUT', '/preferences', body | {'allergies': []})
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('GET', '/profile')[1]['data']['allergies'], ['milk'])
        self.assertIsNotNone(changed['data']['preferences_updated_at'])
        self.assertEqual(self.call('POST', '/goals', {'goal_type': 'maintenance'})[0], 400)
        preview = self.call('POST', '/goals/preview', {'goal_type': 'maintenance'})[1]['data']
        self.call('PUT', '/profile', {'version': original['profile']['version'], 'display_name': 'changed'})
        status, stale = self.call('POST', '/goals', {'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        self.assertIsNone(self.call('GET', '/profile')[1]['data']['goal'])

    def test_dietary_catalog_preview_and_grade_confirmation_are_authenticated(self):
        self.assertEqual(self.call('GET', '/preferences/catalog', authenticated=False)[0], 401)
        catalog = self.call('GET', '/preferences/catalog')[1]['data']
        self.assertEqual(catalog['severities']['severe'], '重度（自报）')
        original = self.call('GET', '/profile')[1]['data']
        body = {'version': original['preferences_version'], 'allergies': ['花生'],
                'allergy_severities': {'peanut': 'severe'}, 'restrictions': ['米饭', '不吃牛肉'], 'preferences': []}
        self.assertEqual(self.call('POST', '/preferences/preview', body, authenticated=False)[0], 401)
        self.assertEqual(self.call('PUT', '/preferences', body)[0], 400)
        preview = self.call('POST', '/preferences/preview', body)[1]['data']
        self.assertEqual(self.call('GET', '/profile')[1]['data'], original)
        self.assertEqual(preview['values']['restrictions'], ['no_beef', 'rice'])
        self.assertEqual(self.call('PUT', '/preferences', body | {
            'allergy_severities': {'peanut': 'mild'}, 'preview_fingerprint': preview['input_fingerprint']})[0], 409)
        confirmed = dict(reversed(list(body.items()))) | {'preview_fingerprint': preview['input_fingerprint']}
        status, result = self.call('PUT', '/preferences', confirmed)
        self.assertEqual(status, 200)
        self.assertEqual(result['data']['allergy_severities'], {'peanut': 'severe'})
        self.assertEqual(self.call('PUT', '/preferences', confirmed)[0], 409)

    def test_dietary_unknown_tags_do_not_save_and_profile_export_contains_grades(self):
        body = {'version': get_profile()['preferences_version'], 'allergies': [], 'allergy_severities': {},
                'restrictions': ['无法核实的规则'], 'preferences': []}
        self.assertEqual(self.call('POST', '/preferences/preview', body)[0], 400)
        body.update({'allergies': ['milk'], 'allergy_severities': {'milk': 'moderate'}, 'restrictions': ['无麸质']})
        preview = self.call('POST', '/preferences/preview', body)[1]['data']
        self.assertEqual(preview['values']['restrictions'], ['gluten_free'])
        self.assertEqual(self.call('PUT', '/preferences', body | {'preview_fingerprint': preview['input_fingerprint']})[0], 200)
        exported = self.call('GET', '/privacy/export?category=profile')[1]['data']['tables']
        self.assertEqual(exported['user_allergies'][0]['severity'], 'moderate')
        self.assertTrue(any(row['field_key'] == 'diet.allergy_severities' for row in exported['profile_field_events']))
        self.assertEqual(self.call('POST', '/privacy/delete', {'category': 'profile', 'confirmation_phrase': 'DELETE_PROFILE'})[0], 200)
        self.assertEqual(self.call('GET', '/profile')[1]['data']['allergy_severities'], {})

    def test_food_catalog_search_contract(self):
        status, payload = self.call("GET", "/foods?q=%E7%B1%B3%E9%A5%AD")
        self.assertEqual(status, 200)
        foods = payload["data"]
        self.assertTrue(any(food["id"] == "rice" and food["kcal"] == 116 for food in foods))
        self.assertLessEqual(len(foods), 30)
        self.assertEqual(self.call("GET", "/foods/frequent")[1]["data"], [])

    def test_training_catalog_fields_and_personal_filter_require_authentication(self):
        self.assertEqual(self.call('GET', '/training-profile/catalog', authenticated=False)[0], 401)
        self.assertEqual(self.call('GET', '/training-plans?profile=true', authenticated=False)[0], 401)
        catalog = self.call('GET', '/training-profile/catalog')[1]['data']
        body = {'version': get_profile()['training']['version'], 'goal_type': 'strength', 'level': 'advanced',
                'equipment': catalog['equipment'], 'equipment_confirmed': True, 'days_per_week': 7,
                'session_minutes': 120, 'pain_notes': '合成提醒', 'liked_exercises': ['卧推'], 'avoided_exercises': []}
        self.assertEqual(self.call('PUT', '/training-profile', body)[0], 200)
        plans = self.call('GET', '/training-plans?profile=true')[1]['data']
        self.assertEqual([row['code'] for row in plans], ['PLAN-05'])
        self.assertEqual(plans[0]['profile_match']['notes'], ['合成提醒'])
        self.assertEqual(self.call('GET', '/training-plans?profile=unknown')[0], 400)
        self.assertEqual(self.call('PUT', '/training-profile', body)[0], 409)

    def test_training_snapshot_is_exported_and_profile_erasure_removes_its_notes(self):
        state = self.call('GET', '/profile')[1]['data']['training']
        self.call('PUT', '/training-profile', {'version': state['version'], 'pain_notes': '合成应清理提醒'})
        version = get_profile()['training']['version']
        self.assertEqual(self.call('POST', '/training-plans/PLAN-01/enroll', {'training_version': version})[0], 201)
        active = self.call('GET', '/training-plans/active')[1]['data']
        self.assertEqual(active['training_snapshot']['notes'], ['合成应清理提醒'])
        exported = self.call('GET', '/privacy/export?category=profile')[1]['data']['tables']
        self.assertTrue(exported['user_plan_enrollments'])
        self.call('POST', '/privacy/delete', {'category': 'profile', 'confirmation_phrase': 'DELETE_PROFILE'})
        cleared = self.call('GET', '/training-plans/active')[1]['data']
        self.assertIsNone(cleared['training_snapshot'])
        self.assertIsNotNone(cleared['training_snapshot_cleared_at'])
        self.assertEqual(cleared['current_training_context']['notes'], [])

    def test_enrollment_http_retries_keep_one_request_and_reject_mismatched_reuse(self):
        body = {'start_date': today(), 'training_version': get_profile()['training']['version']}
        headers = {'Idempotency-Key': 'enrollment-http'}
        first = self.call('POST', '/training-plans/PLAN-01/enroll', body, extra_headers=headers)
        second = self.call('POST', '/training-plans/PLAN-01/enroll', body, extra_headers=headers)
        self.assertEqual(first[0], 201)
        self.assertEqual(first[1]['data']['id'], second[1]['data']['id'])
        self.assertEqual(self.call('POST', '/training-plans/PLAN-02/enroll', body, extra_headers=headers)[0], 409)
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM user_plan_enrollments').fetchone()[0], 1)

    def test_weighted_dietary_preferences_round_trip_and_history_evidence_are_authenticated(self):
        self.call('PUT', '/profile', {'version': get_profile()['profile']['version'], 'formula_sex': 'male', 'height_cm': 175})
        add_measurement({'version': get_profile()['measurements_version'], 'weight_kg': 70})
        goal = preview_goal({'goal_type': 'maintenance'})
        set_goal({'goal_type': 'maintenance', 'preview_fingerprint': goal['input_fingerprint']})
        body = {'version': get_profile()['preferences_version'], 'allergies': [], 'restrictions': [],
            'preferences': [{'category': 'cuisine', 'value_code': 'western', 'weight': .625}],
            'dining': {'max_cost_cny': 100, 'max_cook_minutes': 60, 'flavors': ['清淡'],
                'flavor_weights': {'清淡': -.375}, 'preferred_scenario': 'any'}}
        preview = self.call('POST', '/preferences/preview', body)[1]['data']
        self.assertEqual(self.call('PUT', '/preferences', body | {'preview_fingerprint': preview['input_fingerprint']})[0], 200)
        state = self.call('GET', '/profile')[1]['data']
        self.assertEqual(state['dining']['flavor_weights'], {'清淡': -.375})
        self.assertEqual(state['dining']['preferred_scenario'], 'any')
        with patch('app.application.recommendation.service.configured', return_value=False):
            result = self.call('POST', '/recommendations/meals', {'meal_type': 'dinner'})[1]['data']
        self.assertTrue(result['items'])
        item = result['items'][0]
        self.assertTrue(item['ranking_version'].startswith('recommend-v4-preferences-'))
        self.assertTrue(item['preference_evidence'])
        self.assertIsNotNone(item['recipe_features']['cuisine_label'])
        path = '/recommendations/' + result['session']['id']
        self.assertEqual(self.call('GET', path, authenticated=False)[0], 401)
        self.assertEqual(self.call('GET', path)[1]['data']['items'][0]['preference_evidence'], item['preference_evidence'])
        with connect() as db:
            db.execute("UPDATE recipes SET cuisine_code=NULL,spice_level=NULL,flavors_json='[]'")
        historical = self.call('GET', path)[1]['data']['items'][0]
        self.assertEqual(historical['recipe_features'], item['recipe_features'])
        self.assertEqual(historical['flavors'], item['flavors'])

    def test_weighted_preference_validation_and_expired_priority_confirmation(self):
        body = {'version': get_profile()['preferences_version'], 'allergies': [], 'restrictions': [],
                'preferences': [{'category': 'spice', 'value_code': 'none', 'weight': .375}]}
        self.assertEqual(self.call('POST', '/preferences/preview', body | {'preferences': [{'category': 'unknown', 'value_code': 'x', 'weight': 1}]})[0], 400)
        preview = self.call('POST', '/preferences/preview', body)[1]['data']
        changed = body | {'preferences': [{'category': 'spice', 'value_code': 'none', 'weight': -.375}],
                          'preview_fingerprint': preview['input_fingerprint']}
        self.assertEqual(self.call('PUT', '/preferences', changed)[0], 409)
        self.assertEqual(self.call('GET', '/profile')[1]['data']['preferences'], [])

    def test_avatar_http_is_protected_and_full_hub_reads_one_avatar_version(self):
        self.assertEqual(self.call('GET', '/profile/avatar', authenticated=False)[0], 401)
        empty = self.call('GET', '/profile/avatar')[1]['data']
        body = {'version': empty['version'], 'image_base64': encoded_jpeg('avatar-http'), 'mime_type': 'image/jpeg'}
        self.assertEqual(self.call('POST', '/profile/avatar', body)[0], 400)
        headers = {'Idempotency-Key': 'avatar-http'}
        status, saved = self.call('POST', '/profile/avatar', body, extra_headers=headers)
        self.assertEqual(status, 200)
        current = saved['data']['current']
        self.assertTrue(current['has_image'])
        self.assertEqual(self.call('POST', '/profile/avatar', body, extra_headers=headers)[1]['data']['current'], current)
        summary = self.call('GET', '/profile')[1]['data']['avatar']
        full = self.call('GET', '/profile?include_avatar=true')[1]['data']['avatar']
        self.assertNotIn('image_base64', summary)
        self.assertEqual((summary['version'], full), (current['version'], current))
        self.assertEqual(self.call('GET', '/profile?include_avatar=unknown')[0], 400)

    def test_avatar_http_remove_and_privacy_erasure_do_not_resurrect_old_requests(self):
        empty = self.call('GET', '/profile/avatar')[1]['data']
        body = {'version': empty['version'], 'image_base64': encoded_jpeg('avatar-remove'), 'mime_type': 'image/jpeg'}
        headers = {'Idempotency-Key': 'avatar-old'}
        saved = self.call('POST', '/profile/avatar', body, extra_headers=headers)[1]['data']['current']
        status, removed = self.call('POST', '/profile/avatar', {'version': saved['version'], 'image_base64': None},
                                    extra_headers={'Idempotency-Key': 'avatar-remove'})
        self.assertEqual(status, 200)
        self.assertIsNone(removed['data']['current']['image_base64'])
        retry = self.call('POST', '/profile/avatar', body, extra_headers=headers)[1]['data']
        self.assertTrue(retry['superseded'])
        self.assertIsNone(retry['current']['image_base64'])
        self.call('POST', '/privacy/delete', {'category': 'profile', 'confirmation_phrase': 'DELETE_PROFILE'})
        self.assertEqual(self.call('POST', '/profile/avatar', body, extra_headers=headers)[0], 409)

    def test_height_review_http_requires_a_boolean_acknowledgment_and_current_version(self):
        initial = self.call('GET', '/profile')[1]['data']
        self.assertEqual(initial['height_review_rule']['rule_version'], 'height-entry-review-v1')
        state = self.call('PUT', '/profile', {'version': initial['profile']['version'], 'height_cm': 170})[1]['data']
        body = {'version': state['profile']['version'], 'height_cm': 175}
        status, failure = self.call('PUT', '/profile', body)
        self.assertEqual((status, failure['code']), (409, 'MEASUREMENT_REVIEW_REQUIRED'))
        self.assertEqual(self.call('PUT', '/profile', body | {'height_reviewed': 1})[0], 400)
        status, saved = self.call('PUT', '/profile', body | {'height_reviewed': True})
        self.assertEqual((status, saved['data']['profile']['height_cm']), (200, 175))
        self.assertNotIn('height_reviewed', saved['data']['profile'])
        self.assertEqual(self.call('PUT', '/profile', body | {'height_cm': 190, 'height_reviewed': True})[0], 409)

    def test_measurement_preview_http_is_read_only_and_requires_outlier_confirmation(self):
        state = self.call('GET', '/measurements')[1]['data']
        base = {'version': state['version'], 'measured_at': '2020-01-01T00:00:00Z', 'weight_kg': 70}
        self.assertEqual(self.call('POST', '/measurements', base)[0], 201)
        body = base | {'measured_at': '2020-01-02T00:00:00Z', 'weight_kg': 90, 'waist_cm': 90.25}
        self.assertEqual(self.call('POST', '/measurements/preview', body, authenticated=False)[0], 401)
        self.assertEqual(self.call('POST', '/measurements/preview', body | {'weight_kg': True})[0], 400)
        preview = self.call('POST', '/measurements/preview', body)[1]['data']
        self.assertTrue(preview['review']['requires_review'])
        self.assertEqual(self.call('GET', '/measurements')[1]['data']['total'], 1)
        status, failure = self.call('POST', '/measurements', body)
        self.assertEqual((status, failure['code']), (409, 'MEASUREMENT_REVIEW_REQUIRED'))
        confirmed = body | {'review_fingerprint': preview['input_fingerprint']}
        headers = {'Idempotency-Key': 'review-http'}
        self.assertEqual(self.call('POST', '/measurements', confirmed, extra_headers=headers)[0], 201)
        self.assertEqual(self.call('POST', '/measurements', confirmed, extra_headers=headers)[0], 201)
        history = self.call('GET', '/measurements')[1]['data']
        self.assertEqual(history['total'], 2)
        self.assertEqual((history['items'][0]['weight_kg'], history['items'][0]['waist_cm']), (90, 90.25))
        self.assertTrue(history['items'][0]['measurement_review']['requires_review'])

    def test_measurement_preview_http_fences_new_references_and_erasure(self):
        version = self.call('GET', '/measurements')[1]['data']['version']
        base = {'version': version, 'measured_at': '2020-01-01T00:00:00Z', 'weight_kg': 70}
        self.assertEqual(self.call('POST', '/measurements', base)[0], 201)
        body = base | {'measured_at': '2020-01-02T00:00:00Z', 'weight_kg': 90}
        preview = self.call('POST', '/measurements/preview', body)[1]['data']
        self.assertEqual(self.call('POST', '/measurements', base | {
            'measured_at': '2020-01-01T12:00:00Z', 'weight_kg': 71})[0], 201)
        status, stale = self.call('POST', '/measurements', body | {'review_fingerprint': preview['input_fingerprint']})
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('GET', '/measurements')[1]['data']['total'], 2)
        self.assertEqual(self.call('POST', '/privacy/delete', {'category': 'profile', 'confirmation_phrase': 'DELETE_PROFILE'})[0], 200)
        self.assertEqual(self.call('POST', '/measurements/preview', body)[0], 409)
        self.assertEqual(self.call('POST', '/measurements', body | {'review_fingerprint': preview['input_fingerprint']})[0], 409)

    def test_measurement_history_http_has_time_waist_and_idempotent_append_contract(self):
        self.assertEqual(self.call('GET', '/measurements', authenticated=False)[0], 401)
        state = self.call('GET', '/measurements?limit=1')[1]['data']
        body = {'version': state['version'], 'weight_kg': 70.5, 'waist_cm': 81.5,
                'measured_at': '2020-01-01T08:00:00+08:00'}
        headers = {'Idempotency-Key': 'measurement-http'}
        self.assertEqual(self.call('POST', '/measurements', body, extra_headers=headers)[0], 201)
        self.assertEqual(self.call('POST', '/measurements', body, extra_headers=headers)[0], 201)
        history = self.call('GET', '/measurements?limit=1')[1]['data']
        self.assertEqual(history['total'], 1)
        self.assertEqual((history['items'][0]['measured_at'], history['items'][0]['waist_cm']),
                         ('2020-01-01T00:00:00+00:00', 81.5))
        self.assertEqual(self.call('POST', '/measurements', body | {'weight_kg': 72}, extra_headers=headers)[0], 409)
        self.assertEqual(self.call('POST', '/measurements', body | {'measured_at': '2020-01-01T08:00:00'})[0], 400)
        self.assertEqual(self.call('GET', '/measurements?limit=1.5')[0], 400)

    def test_pending_measurement_http_cannot_restore_erased_profile_data(self):
        body = {'version': self.call('GET', '/measurements')[1]['data']['version'], 'weight_kg': 70}
        self.assertEqual(self.call('POST', '/privacy/delete', {'category': 'profile', 'confirmation_phrase': 'DELETE_PROFILE'})[0], 200)
        status, stale = self.call('POST', '/measurements', body, extra_headers={'Idempotency-Key': 'old-pending'})
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('GET', '/measurements')[1]['data']['total'], 0)

    def test_measurement_cursor_http_pages_one_snapshot_and_rejects_append(self):
        version = self.call('GET', '/measurements')[1]['data']['version']
        for day in (1, 2, 3):
            self.assertEqual(self.call('POST', '/measurements', {'version': version, 'weight_kg': 70,
                'measured_at': f'2020-01-{day:02d}T00:00:00Z'})[0], 201)
        first = self.call('GET', '/measurements?limit=1')[1]['data']
        path = '/measurements?limit=1&cursor=' + first['next_cursor']
        status, page = self.call('GET', path)
        self.assertEqual(status, 200)
        self.assertNotEqual(page['data']['items'][0]['id'], first['items'][0]['id'])
        self.assertEqual(page['data']['history_version'], first['history_version'])
        self.assertEqual(self.call('POST', '/measurements', {'version': version, 'weight_kg': 70,
            'measured_at': '2021-01-01T00:00:00Z'})[0], 201)
        status, stale = self.call('GET', path)
        self.assertEqual((status, stale['code']), (409, 'VERSION_CONFLICT'))
        self.assertEqual(self.call('GET', '/measurements?limit=1')[1]['data']['total'], 4)

    def test_measurement_cursor_http_rejects_offset_and_empty_or_malformed_tokens(self):
        for path in ('/measurements?offset=0', '/measurements?offset=', '/measurements?cursor=',
                     '/measurements?cursor=bad.token', '/measurements?limit=', '/measurements?cursor=x'):
            with self.subTest(path=path):
                self.assertEqual(self.call('GET', path)[0], 400)

    def test_measurement_http_keeps_nanoseconds_and_rejects_same_manual_instant(self):
        version = self.call('GET', '/measurements')[1]['data']['version']
        first = {'version': version, 'weight_kg': 70, 'measured_at': '2020-01-01T00:00:00.000000001Z'}
        self.assertEqual(self.call('POST', '/measurements', first, extra_headers={'Idempotency-Key': 'nano-first'})[0], 201)
        equivalent = first | {'measured_at': '2020-01-01T08:00:00.000000001+08:00'}
        for path in ('/measurements', '/measurements/preview'):
            status, duplicate = self.call('POST', path, equivalent, extra_headers={'Idempotency-Key': 'nano-new-key'})
            self.assertEqual((status, duplicate['code']), (409, 'MEASUREMENT_TIME_CONFLICT'))
        self.assertEqual(self.call('POST', '/measurements', first | {'measured_at': '2020-01-01T00:00:00.000000002Z'})[0], 201)
        page = self.call('GET', '/measurements?limit=1')[1]['data']
        self.assertEqual(page['items'][0]['measured_at'], '2020-01-01T00:00:00.000000002+00:00')
        self.assertEqual(page['items'][0]['time_status'], 'known')

    def test_measurement_http_reports_unknown_clocks_and_rejects_precision_loss(self):
        with connect() as db:
            db.execute("INSERT INTO body_measurements(id,user_id,measured_at,weight_kg) VALUES ('legacy-clock','local-user','2020-01-01T00:00:00',70)")
        state = self.call('GET', '/profile')[1]['data']
        self.assertEqual(state['measurement_time_status'], 'unknown')
        self.assertEqual(self.call('GET', '/measurements')[1]['data']['items'][0]['time_status'], 'unknown')
        self.assertEqual(self.call('POST', '/workouts/estimate', {'workout_type': 'walking', 'minutes': 10})[0], 400)
        self.assertEqual(self.call('POST', '/measurements', {'version': state['measurements_version'],
            'weight_kg': 70, 'measured_at': '2020-01-01T00:00:00.1234567891Z'})[0], 400)

    def test_device_measurement_revision_http_retains_old_values_and_excludes_old_time_from_calculation(self):
        _, connection = self.call('POST', '/devices', {'provider': 'health_connect'})
        path = f"/devices/{connection['data']['id']}/samples"
        weight = {'external_id': 'weight-revision', 'sample_type': 'body_weight', 'local_date': '2020-01-10',
                  'start_at': '2020-01-10T00:00:00Z', 'value': 70, 'source_metadata': device_source_origin()}
        other = weight | {'external_id': 'other-weight', 'start_at': '2020-01-09T00:00:00Z', 'local_date': '2020-01-09',
                          'value': 75, 'source_metadata': device_source_origin(record='other')}
        self.assertEqual(self.call('POST', path, {'samples': [weight, other]})[0], 201)
        _, first = self.call('GET', '/measurements?limit=1')
        cursor = first['data']['next_cursor']
        changed = weight | {'value': 69, 'start_at': '2020-01-01T00:00:00Z', 'local_date': '2020-01-01',
                            'source_metadata': device_source_origin(2)}
        self.assertEqual(self.call('POST', path, {'samples': [changed]})[0], 201)
        self.assertEqual(self.call('GET', '/measurements?limit=1&cursor=' + cursor)[0], 409)
        _, history = self.call('GET', '/measurements')
        rows = history['data']['items']
        old = next(row for row in rows if row['weight_kg'] == 70)
        new = next(row for row in rows if row['weight_kg'] == 69)
        self.assertEqual((old['revision_status'], new['revision_status']), ('superseded', 'current'))
        self.assertEqual((new['replaces_measurement_id'], old['superseded_by']), (old['id'], new['id']))
        _, estimate = self.call('POST', '/workouts/estimate', {'workout_type': 'walking', 'minutes': 30})
        self.assertEqual(estimate['data']['weight_kg'], 75)

    def test_device_measurement_revision_http_delete_clears_full_chain_and_current_projection(self):
        _, connection = self.call('POST', '/devices', {'provider': 'health_connect'})
        path = f"/devices/{connection['data']['id']}"
        weight = {'external_id': 'weight-revision', 'sample_type': 'body_weight', 'local_date': '2020-01-10',
                  'start_at': '2020-01-10T00:00:00Z', 'value': 70, 'source_metadata': device_source_origin()}
        self.call('POST', path + '/samples', {'samples': [weight]})
        self.call('POST', path + '/samples', {'samples': [weight | {'value': 72, 'source_metadata': device_source_origin(2)}]})
        _, erased = self.call('DELETE', path + '?delete_history=true')
        self.assertEqual(erased['data']['removed_measurements'], 2)
        self.assertEqual(self.call('GET', '/measurements')[1]['data']['total'], 0)
        self.assertIsNone(self.call('GET', '/profile')[1]['data']['measurement'])
        with connect() as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_device_body_history_http_is_authenticated_versioned_and_keeps_prior_values(self):
        connection = self.call('POST', '/devices', {'provider': 'health_connect'})[1]['data']['id']
        path = f'/devices/{connection}/body-history?limit=1'
        self.assertEqual(self.call('GET', path, authenticated=False)[0], 401)
        sample = {'external_id': 'weight', 'sample_type': 'body_weight', 'local_date': '2020-01-01',
                  'start_at': '2020-01-01T00:00:00.000000001Z', 'value': 70,
                  'source_metadata': device_source_origin()}
        self.assertEqual(self.call('POST', f'/devices/{connection}/samples', {'samples': [sample]})[0], 201)
        sample2 = sample | {'value': 71, 'source_metadata': device_source_origin(2)}
        self.assertEqual(self.call('POST', f'/devices/{connection}/samples', {'samples': [sample2]})[0], 201)
        first = self.call('GET', path)[1]['data']
        last = self.call('GET', path + '&cursor=' + first['next_cursor'])[1]['data']
        self.assertEqual((first['items'][0]['snapshot']['value'], last['items'][0]['snapshot']['value']), (71, 70))
        self.assertEqual(first['items'][0]['snapshot']['source_metadata']['app_id'], 'qa.synthetic.scale')
        self.assertEqual(self.call('POST', f'/devices/{connection}/samples', {'samples': [sample]})[0], 409)
        self.assertEqual(self.call('GET', path)[1]['data']['total'], 2)

    def test_device_body_history_http_erasure_includes_versions_and_rejects_bad_cursor(self):
        connection = self.call('POST', '/devices', {'provider': 'health_connect'})[1]['data']['id']
        root = f'/devices/{connection}/body-history'
        for suffix in ('?limit=', '?cursor=', '?cursor=bad.token', '?offset=0'):
            self.assertEqual(self.call('GET', root + suffix)[0], 400)
        self.assertEqual(self.call('POST', f'/devices/{connection}/samples', {'samples': [{
            'external_id': 'weight', 'sample_type': 'body_weight', 'local_date': '2020-01-01',
            'start_at': '2020-01-01T00:00:00Z', 'value': 70}]})[0], 201)
        self.assertEqual(self.call('GET', root)[1]['data']['total'], 1)
        self.call('POST', '/privacy/delete', {'category': 'profile', 'confirmation_phrase': 'DELETE_PROFILE'})
        self.assertEqual(self.call('GET', root)[0], 404)
        self.assertEqual(self.call('GET', '/privacy/export?category=all')[1]['data']['tables']['device_body_sample_versions'], [])

    def test_calibration_http_auth_and_boundary_validation_are_read_only(self):
        before = get_profile()
        self.assertEqual(self.call('GET', '/metabolism/calibrations', authenticated=False)[0], 401)
        body = {'version': before['profile']['version'], 'action': 'calibrate', 'days': 14,
                'intake_complete': True, 'measurements_reviewed': True}
        self.assertEqual(self.call('POST', '/metabolism/calibrations/preview', body, authenticated=False)[0], 401)
        for change in ({'days': 14.5}, {'days': 29}, {'intake_complete': 'true'}, {'measurements_reviewed': 1}):
            self.assertEqual(self.call('POST', '/metabolism/calibrations/preview', body | change)[0], 400)
        status, preview = self.call('POST', '/metabolism/calibrations/preview', body)
        self.assertEqual(status, 200)
        self.assertFalse(preview['data']['can_apply'])
        self.assertTrue(all(row['kcal'] is None for row in preview['data']['snapshot']['daily_intake']))
        self.assertEqual(self.call('POST', '/metabolism/calibrations', body)[0], 400)
        self.assertEqual(get_profile(), before)

    def test_calibration_http_confirmation_erasure_and_explicit_source_recovery(self):
        settings = get_profile()['metabolism']
        config = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                                'activity_factor_override', 'locked_fields', 'target_eligibility')}
        config.update({'bmr_method': 'manual', 'manual_bmr_kcal': 1600})
        _, proposal = self.call('POST', '/metabolism/preview', config)
        self.assertEqual(self.call('PUT', '/metabolism', config | {'preview_fingerprint': proposal['data']['input_fingerprint']})[0], 200)
        _, goal = self.call('POST', '/goals/preview', {'goal_type': 'maintenance'})
        self.call('POST', '/goals', {'goal_type': 'maintenance', 'preview_fingerprint': goal['data']['input_fingerprint']})
        start = date.fromisoformat(today()) - timedelta(days=14)
        for index in range(14):
            day = (start + timedelta(days=index)).isoformat()
            fat_mass, weight = 15 - index * 0.04, 70 - index * 0.04
            self.assertEqual(self.call('POST', '/measurements', {'version': get_profile()['measurements_version'],
                'weight_kg': weight, 'body_fat_pct': fat_mass / weight * 100, 'measured_at': day + 'T04:00:00Z'})[0], 201)
            self.assertEqual(self.call('POST', '/meals', {'local_date': day, 'meal_type': 'lunch', 'status': 'CONSUMED',
                'items': [{'display_name': '合成全日实吃', 'amount': 1, 'unit': '份', 'kcal': 2000}]})[0], 201)
        body = {'version': get_profile()['profile']['version'], 'action': 'calibrate', 'days': 14,
                'intake_complete': True, 'measurements_reviewed': True}
        _, preview = self.call('POST', '/metabolism/calibrations/preview', body)
        self.assertTrue(preview['data']['can_apply'], preview['data']['missing_fields'])
        request = body | {'preview_fingerprint': preview['data']['input_fingerprint']}
        status, saved = self.call('POST', '/metabolism/calibrations', request)
        self.assertEqual(status, 200)
        ident = saved['data']['calibration']['id']
        self.assertEqual(saved['data']['target']['tdee_kcal'], 2378)
        self.assertEqual(self.call('POST', '/metabolism/calibrations', request)[0], 409)
        self.assertEqual(self.call('GET', '/metabolism/calibrations/' + ident, authenticated=False)[0], 401)
        self.assertEqual(len(self.call('GET', '/metabolism/calibrations/' + ident)[1]['data']['snapshot']['used_measurements']), 14)
        self.assertEqual(self.call('POST', '/privacy/delete', {'category': 'diet', 'confirmation_phrase': 'DELETE_DIET'})[0], 200)
        self.assertEqual(self.call('GET', '/metabolism/calibrations/' + ident)[0], 404)
        self.assertIsNone(get_profile()['target'])
        self.assertFalse(self.call('GET', '/analytics/days?date=' + today())[1]['data']['has_target'])
        restore = {'version': get_profile()['profile']['version'], 'action': 'use_activity_factor'}
        _, preview = self.call('POST', '/metabolism/calibrations/preview', restore)
        self.assertTrue(preview['data']['can_apply'])
        status, restored = self.call('POST', '/metabolism/calibrations', restore | {'preview_fingerprint': preview['data']['input_fingerprint']})
        self.assertEqual(status, 200)
        self.assertEqual(restored['data']['metabolism']['tdee_method'], 'activity')
        self.assertEqual(restored['data']['target']['tdee_kcal'], 2200)

    def test_goal_details_http_are_previewed_fenced_saved_and_exported(self):
        state = get_profile()
        settings = state['metabolism']
        config = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                                'activity_factor_override', 'locked_fields', 'target_eligibility')}
        config.update({'bmr_method': 'manual', 'manual_bmr_kcal': 1600, 'activity_factor_override': 1.5})
        _, proposal = self.call('POST', '/metabolism/preview', config)
        self.assertEqual(self.call('PUT', '/metabolism', config | {'preview_fingerprint': proposal['data']['input_fingerprint']})[0], 200)
        deadline = (date.fromisoformat(today()) + timedelta(days=90)).isoformat()
        body = {'goal_type': 'fat_loss', 'target_weight_kg': 65.5, 'target_date': deadline,
                'calorie_adjustment_override': -321.25}
        self.assertEqual(self.call('POST', '/goals/preview', body, authenticated=False)[0], 401)
        for change in ({'target_date': '2026-02-30'}, {'calorie_adjustment_override': True},
                       {'calorie_adjustment': -400}):
            self.assertEqual(self.call('POST', '/goals/preview', body | change)[0], 400)
        _, preview = self.call('POST', '/goals/preview', body)
        self.assertIsNone(get_profile()['goal'])
        self.assertEqual(preview['data']['proposed_target']['target_kcal'], 2079)
        request = body | {'preview_fingerprint': preview['data']['input_fingerprint']}
        self.assertEqual(self.call('POST', '/goals', request | {'target_date': None})[0], 409)
        status, saved = self.call('POST', '/goals', request)
        self.assertEqual(status, 201)
        self.assertEqual(saved['data']['goal']['target_date'], deadline)
        self.assertEqual(saved['data']['target']['inputs']['calorie_adjustment_kcal'], -321.25)
        self.assertEqual(self.call('POST', '/goals', request)[0], 409)
        exported = self.call('GET', '/privacy/export?category=profile')[1]['data']['tables']['goals'][0]
        self.assertEqual(exported['calorie_adjustment_override'], -321.25)
        self.assertEqual(exported['target_date'], deadline)

    def test_activity_profile_http_versions_snapshot_export_and_erasure(self):
        before = get_profile()
        body = {'version': before['profile']['version'], 'height_cm': 175, 'formula_sex': 'male',
                'activity_level': 'moderate', 'occupation_activity': 'standing', 'average_steps_per_day': 7500}
        status, saved = self.call('PUT', '/profile', body)
        self.assertEqual(status, 200)
        profile = saved['data']['profile']
        self.assertEqual(profile['activity_profile_source'], 'user_reported')
        self.assertNotEqual(profile['activity_profile_version'], before['profile']['activity_profile_version'])
        self.assertEqual(self.call('PUT', '/profile', body | {'average_steps_per_day': 9000})[0], 409)
        for change in ({'average_steps_per_day': True}, {'average_steps_per_day': 8.5},
                       {'average_steps': 8000}, {'activity_profile_source': 'device'}):
            self.assertEqual(self.call('PUT', '/profile', {'version': profile['version']} | change)[0], 400)
        self.assertEqual(self.call('POST', '/measurements', {'version': saved['data']['measurements_version'], 'weight_kg': 70})[0], 201)
        _, proposal = self.call('POST', '/goals/preview', {'goal_type': 'maintenance'})
        status, state = self.call('POST', '/goals', {'goal_type': 'maintenance',
            'preview_fingerprint': proposal['data']['input_fingerprint']})
        self.assertEqual(status, 201)
        inputs = state['data']['target']['inputs']
        self.assertEqual((inputs['occupation_activity'], inputs['average_steps_per_day']), ('standing', 7500))
        self.assertEqual(inputs['activity_profile_version'], profile['activity_profile_version'])
        exported = self.call('GET', '/privacy/export?category=profile')[1]['data']['tables']['profiles'][0]
        self.assertEqual(exported['average_steps_per_day'], 7500)
        self.assertEqual(self.call('POST', '/privacy/delete', {'category': 'profile', 'confirmation_phrase': 'DELETE_PROFILE'})[0], 200)
        self.assertEqual(self.call('PUT', '/profile', body)[0], 409)
        current = get_profile()['profile']
        self.assertIsNone(current['average_steps_per_day'])
        self.assertIsNone(current['occupation_activity'])
        self.assertIsNone(current['activity_profile_source'])

    def test_habit_summary_http_marks_missing_fiber_and_provisional_today(self):
        day = today()
        self.assertEqual(self.call("GET", f"/analytics/habits?start={day}&end={day}",
                                   authenticated=False)[0], 401)
        self.assertEqual(self.call("POST", "/meals", {"local_date": day,
            "meal_type": "lunch", "items": [{"display_name": "未知纤维午餐",
                "amount": 100, "unit": "g", "kcal": 250}]})[0], 201)
        self.assertEqual(self.call("POST", "/water-logs", {"local_date": day,
            "amount_ml": 300})[0], 201)
        status, response = self.call("GET", f"/analytics/habits?start={day}&end={day}")
        self.assertEqual(status, 200)
        data = response["data"]
        self.assertEqual(data["water"]["recorded_ml"], 300)
        self.assertEqual(data["fiber"]["unknown_items"], 1)
        self.assertIsNone(data["fiber"]["known_g"])
        self.assertEqual(data["closed_days"], 0)
        self.assertIsNone(data["meals"]["three_meal_logging_pct"])
        self.assertIsNone(data["training"]["completion_pct"])
        future = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        self.assertEqual(self.call("GET", f"/analytics/habits?start={future}&end={future}")[1]
                         ["data"]["observed_days"], 0)
        self.assertEqual(self.call("GET", f"/analytics/habits?start={future}&end={day}")[0], 400)

    def test_partial_macro_presence_is_visible_in_day_and_period_contracts(self):
        day = today()
        item = {"display_name": "宏量未知样本", "amount": 1, "unit": "份",
                "kcal": 220, "carb_g": 0, "protein_g": 10}
        status, created = self.call("POST", "/meals", {
            "local_date": day, "meal_type": "lunch", "items": [item]})
        self.assertEqual(status, 201)
        meal_id = created["data"]["id"]
        self.assertEqual(created["data"]["items"][0]["nutrient_known_mask"], 3)
        daily = self.call("GET", f"/nutrition/days/{day}")[1]["data"]["summary"]
        self.assertEqual(daily["incomplete_macro_items"], 1)
        period = self.call("GET", f"/analytics/macros?start={day}&end={day}")[1]["data"]
        self.assertEqual(period["incomplete_items"], 1)
        item["fat_g"] = 0
        status, updated = self.call("POST", f"/meals/{meal_id}", {"items": [item], 'version': created['data']['version']})
        self.assertEqual(status, 200)
        self.assertEqual(updated["data"]["items"][0]["nutrient_known_mask"], 7)
        self.assertEqual(self.call("GET", f"/nutrition/days/{day}")[1]["data"]
                         ["summary"]["incomplete_macro_items"], 0)

    def test_training_plan_filter_contract(self):
        status, payload = self.call("GET", "/training-plans?level=beginner&goal_type=fat_loss")
        self.assertEqual(status, 200)
        self.assertEqual([plan["code"] for plan in payload["data"]], ["PLAN-02"])
        self.assertEqual(self.call("GET", "/training-plans?level=expert")[0], 400)
        self.assertEqual(self.call("GET", "/training-plans?goal_type=medical_rehab")[0], 400)

    def test_plan_follow_http_updates_fitness_and_analytics(self):
        day = today()
        status, enrolled = self.call("POST", "/training-plans/PLAN-03/enroll", {"start_date": day})
        self.assertEqual(status, 201)
        session = self.call("GET", f"/fitness/days/{day}")[1]["data"]["active_plan"]["today_session"]
        self.assertEqual(session["title"], "上肢 A")
        self.assertEqual(session["scheduled_date"], day)
        status, replaced = self.call("POST", f"/training-plans/active/sessions/{session['id']}/replace",
                                     {"index": 0, "replacement": "哑铃卧推 4×8", "reason": "器械条件调整"})
        self.assertEqual(status, 200)
        self.assertEqual(replaced["data"]["exercises"][0], "哑铃卧推 4×8")
        self.assertEqual(replaced["data"]["original_exercises"][0], "卧推 4×6-8")
        workout = {"local_date": day, "workout_type": "strength", "minutes": 45, 'kcal': 100,
                   "plan_session_id": session["id"],
                   "sets": [{"exercise_name": "哑铃卧推", "set_no": 1, "weight_kg": 40, "reps": 8}]}
        status, created = self.workout(workout)
        self.assertEqual(status, 201)
        self.assertEqual(created["data"]["plan_instance_id"], enrolled["data"]["id"])
        self.assertEqual(created["data"]["total_volume"], 320)
        self.assertEqual(self.workout(workout)[0], 400)
        fitness = self.call("GET", f"/fitness/days/{day}")[1]["data"]
        self.assertEqual(fitness["active_plan"]["progress"]["completed"], 0)
        self.assertEqual(fitness["active_plan"]["progress"]["partial"], 1)
        self.assertEqual(fitness["active_plan"]["today_session"]["status"], "PARTIAL")
        self.assertEqual(fitness["workouts"][0]["plan_session_title"], "上肢 A")
        self.assertEqual(self.call("GET", f"/analytics/energy?start={day}&end={day}")[1]
                         ["data"]["series"][0]["training_volume"], 320)

    def test_dining_preferences_http_contract(self):
        body = {"version": self.call("GET", "/profile")[1]["data"]["preferences_version"], "allergies": [], "restrictions": [], "preferences": [],
                "dining": {"max_cost_cny": 20, "max_cook_minutes": 10,
                           "flavors": ["清淡"], "flavor_weights": {"清淡": 1}, "preferred_scenario": "self_cook"}}
        body['preview_fingerprint'] = self.call('POST', '/preferences/preview', body)[1]['data']['input_fingerprint']
        self.assertEqual(self.call("PUT", "/preferences", body)[0], 200)
        profile = self.call("GET", "/profile")[1]["data"]
        self.assertEqual(profile["dining"]["max_cook_minutes"], 10)
        status, payload = self.call("POST", "/recommendations/meals", {"meal_type": "dinner"})
        self.assertEqual(status, 201)
        self.assertTrue(payload["data"]["items"])
        for item in payload["data"]["items"]:
            self.assertLessEqual(item["estimated_cost_cny"], 20)
            self.assertLessEqual(item["prep_minutes"] + item["cook_minutes"], 10)
        body["dining"]["flavors"] = ["unknown"]
        self.assertEqual(self.call("PUT", "/preferences", body)[0], 400)

    def test_privacy_export_and_confirmed_category_deletion(self):
        day = today()
        self.assertEqual(self.call("PUT", "/profile", {"version": self.call("GET", "/profile")[1]["data"]["profile"]["version"], "display_name": "需要导出的用户",
            "birth_date": "1998-05-01", "formula_sex": "female", "height_cm": 165,
            "activity_level": "light"})[0], 200)
        self.assertEqual(self.call("POST", "/measurements", {'version': get_profile()['measurements_version'], "weight_kg": 58})[0], 201)
        trend = self.call("GET", f"/analytics/body-composition?start={day}&end={day}")[1]["data"]["series"]
        self.assertEqual(trend[0]["weight_kg"], 58.0)
        self.assertIsNone(trend[0]["body_fat_pct"])
        self.assertEqual(self.call("POST", "/goals", {"goal_type": "maintenance", "preview_fingerprint": self.call("POST", "/goals/preview", {"goal_type": "maintenance"})[1]["data"]["input_fingerprint"]})[0], 201)
        self.assertEqual(self.call("POST", "/meals", {"local_date": day, "meal_type": "lunch",
            "items": [{"display_name": "米饭", "amount": 100, "unit": "g", "kcal": 116}]})[0], 201)
        self.assertEqual(self.workout({"local_date": day,
            "workout_type": "walking", "minutes": 30})[0], 201)
        self.assertEqual(self.call("POST", "/recommendations/meals", {"meal_type": "dinner"})[0], 201)
        self.assertEqual(self.call("GET", "/privacy/export", authenticated=False)[0], 401)
        status, exported = self.call("GET", "/privacy/export?category=all")
        self.assertEqual(status, 200)
        tables = exported["data"]["tables"]
        self.assertEqual(tables["users"][0]["display_name"], "需要导出的用户")
        self.assertEqual(len(tables["meals"]), 1)
        self.assertEqual(len(tables["workout_sessions"]), 1)
        self.assertTrue(tables["recommendation_sessions"])
        self.assertNotIn("token_ref", str(exported))
        preview = self.call("GET", "/privacy/delete-preview?category=diet")[1]["data"]
        self.assertEqual(preview["counts"]["meals"], 1)
        self.assertEqual(self.call("POST", "/privacy/delete", {"category": "diet",
            "confirmation_phrase": "wrong"})[0], 400)
        self.assertEqual(len(self.call("GET", "/privacy/export?category=diet")[1]["data"]["tables"]["meals"]), 1)
        self.assertEqual(self.call("POST", "/privacy/delete", {"category": "diet",
            "confirmation_phrase": preview["confirmation_phrase"]})[0], 200)
        after_diet = self.call("GET", "/privacy/export?category=all")[1]["data"]["tables"]
        self.assertEqual(after_diet["meals"], [])
        self.assertEqual(after_diet["recommendation_sessions"], [])
        self.assertEqual(len(after_diet["workout_sessions"]), 1)
        self.assertEqual(self.call("POST", "/privacy/delete", {"category": "all",
            "confirmation_phrase": "DELETE_ALL"})[0], 200)
        after_all = self.call("GET", "/privacy/export?category=all")[1]["data"]["tables"]
        self.assertEqual(after_all["users"][0]["display_name"], "我")
        self.assertEqual(after_all["workout_sessions"], [])
        self.assertEqual(after_all["body_measurements"], [])
        self.assertEqual(after_all["goals"], [])
        self.assertEqual(after_all["outbox_events"], [])

    def test_cross_hub_http_flow(self):
        day = today()
        self.assertEqual(self.call("PUT", "/profile", {"version": self.call("GET", "/profile")[1]["data"]["profile"]["version"], "display_name": "联调用户",
            "birth_date": "1998-05-01", "formula_sex": "female", "height_cm": 165,
            "activity_level": "light"})[0], 200)
        self.assertEqual(self.call("POST", "/measurements", {'version': get_profile()['measurements_version'], "weight_kg": 58})[0], 201)
        self.assertEqual(self.call("POST", "/goals", {"goal_type": "maintenance", "preview_fingerprint": self.call("POST", "/goals/preview", {"goal_type": "maintenance"})[1]["data"]["input_fingerprint"]})[0], 201)
        preferences = {'version': get_profile()['preferences_version'], 'allergies': ['花生'], 'restrictions': [], 'preferences': []}
        preview = self.call('POST', '/preferences/preview', preferences)[1]['data']
        self.assertEqual(self.call('PUT', '/preferences', preferences | {'preview_fingerprint': preview['input_fingerprint']})[0], 200)
        plans = self.call("GET", "/training-plans")[1]["data"]
        self.assertGreaterEqual(len(plans), 5)
        self.assertEqual(self.call("POST", f"/training-plans/{plans[0]['id']}/enroll", {})[0], 201)
        self.assertEqual(self.workout({"local_date": day,
            "workout_type": "walking", "minutes": 30})[0], 201)
        status, recommended = self.call("POST", "/recommendations/meals", {
            "local_date": day, "meal_type": "dinner", "scenario": "self_cook"})
        self.assertEqual(status, 201)
        items = recommended["data"]["items"]
        self.assertTrue(items)
        self.assertEqual(self.call("GET", f"/analytics/macros?start={day}&end={day}")[1]
                         ["data"]["intake_kcal"], 0)
        status, accepted = self.call("POST", f"/recommendations/{items[0]['id']}/accept", {"servings": 1})
        self.assertEqual(status, 201)
        meal_id = accepted["data"]["meal_id"]
        self.assertEqual(self.call("GET", f"/nutrition/days/{day}")[1]["data"]["summary"]
                         ["energy"]["intake_kcal"], 0)
        self.assertEqual(self.call("POST", f"/meals/{meal_id}", {"status": "CONSUMED", "version": self.call("GET", f"/meals/{meal_id}")[1]["data"]["version"]})[0], 200)
        macros = self.call("GET", f"/analytics/macros?start={day}&end={day}")[1]["data"]
        self.assertGreater(macros["intake_kcal"], 0)
        self.assertGreater(macros["actual"]["protein_g"], 0)
        energy_point = (self.call("GET", f"/analytics/energy?start={day}&end={day}")[1]
                        ["data"]["series"][0])
        self.assertGreater(energy_point["expenditure_kcal"], 0)
        self.assertGreater(energy_point["tdee_kcal"], energy_point["bmr_kcal"])

    def test_goal_preview_http_requires_confirmation_and_preserves_inputs(self):
        self.assertEqual(self.call("POST", "/goals/preview",
                                   {"goal_type": "fat_loss"}, authenticated=False)[0], 401)
        status, incomplete = self.call("POST", "/goals/preview", {"goal_type": "fat_loss"})
        self.assertEqual(status, 200)
        self.assertFalse(incomplete["data"]["ready"])
        self.assertEqual(self.call("PUT", "/profile", {"version": self.call("GET", "/profile")[1]["data"]["profile"]["version"], "display_name": "试算用户",
            "birth_date": "1998-05-01", "formula_sex": "female", "height_cm": 165,
            "activity_level": "light"})[0], 200)
        self.assertEqual(self.call("POST", "/measurements", {'version': get_profile()['measurements_version'], "weight_kg": 58})[0], 201)
        status, preview = self.call("POST", "/goals/preview", {"goal_type": "maintenance"})
        self.assertEqual(status, 200)
        self.assertTrue(preview["data"]["ready"])
        self.assertEqual(self.call("POST", "/goals", {"goal_type": "maintenance",
            "preview_fingerprint": "0" * 64})[0], 409)
        self.assertIsNone(self.call("GET", "/profile")[1]["data"]["goal"])
        confirmed = self.call("POST", "/goals", {"goal_type": "maintenance",
            "preview_fingerprint": preview["data"]["input_fingerprint"]})
        self.assertEqual(confirmed[0], 201)
        target = confirmed[1]["data"]["target"]
        self.assertEqual(target["inputs"]["measurement_id"],
                         confirmed[1]["data"]["measurement"]["id"])
        self.assertEqual(target["kcal"], preview["data"]["proposed_target"]["target_kcal"])


if __name__ == "__main__":
    unittest.main()
