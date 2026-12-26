"""Unit & HTTP black-box tests for multi-user registration, admin approval, isolation, and AI quota."""
from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from app.api.http import NutriPulseServer
from app.infrastructure.db.database import migrate
from app.infrastructure.db.seed import seed
from app.infrastructure.llm import CachedModelProvider, LLMConfig, OpenAICompatibleProvider
from app.shared.errors import ApiError
from app.shared.util import user_scope


class _MockLLMHandler(BaseHTTPRequestHandler):
    calls = 0

    def log_message(self, format, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        type(self).calls += 1
        raw = json.dumps(
            {"choices": [{"message": {"content": '{"title":"温和提醒","reason":"稳步推进"}'}}]}
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class AuthAdminAndQuotaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "auth.sqlite3")
        self.env = patch.dict(
            os.environ,
            {
                "NUTRIPULSE_DB": self.db_path,
                "NUTRIPULSE_API_TOKEN": "a" * 32,
                "NUTRIPULSE_ADMIN_USERNAME": "admin",
                "NUTRIPULSE_ADMIN_PASSWORD": "AdminPass123",
                "NUTRIPULSE_DEFAULT_DAILY_AI_QUOTA": "2",
                "NUTRIPULSE_WEATHER_DISABLED": "1",
            },
            clear=False,
        )
        self.env.start()
        migrate()
        seed()
        self.server = NutriPulseServer(("127.0.0.1", 0))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        _MockLLMHandler.calls = 0
        self.llm_server = HTTPServer(("127.0.0.1", 0), _MockLLMHandler)
        self.llm_port = self.llm_server.server_address[1]
        self.llm_thread = threading.Thread(target=self.llm_server.serve_forever, daemon=True)
        self.llm_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.llm_server.shutdown()
        self.llm_server.server_close()
        self.llm_thread.join(timeout=2)
        self.env.stop()
        self.tmp.cleanup()

    def call(self, method: str, path: str, body: dict | None = None, token: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        raw = None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = text
        return resp.status, parsed

    def test_register_requires_admin_approval_and_isolates_user_data(self):
        # 1. Web admin console serves HTML at GET /admin
        status, html = self.call("GET", "/admin")
        self.assertEqual(status, 200)
        self.assertIn("NutriPulse 管理员控制台", html)

        # 2. New user registers -> status PENDING, login blocked
        status, reg = self.call(
            "POST",
            "/api/v1/auth/register",
            {"username": "alice", "password": "password123", "display_name": "爱丽丝", "note": "组员 A"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(reg["data"]["status"], "PENDING")
        alice_id = reg["data"]["user_id"]

        status, denied = self.call("POST", "/api/v1/auth/login", {"username": "alice", "password": "password123"})
        self.assertEqual(status, 403)
        self.assertEqual(denied["code"], "ACCOUNT_PENDING")

        # 3. Admin logs in, inspects pending queue, approves Alice with quota=2
        status, admin_login = self.call("POST", "/api/v1/auth/login", {"username": "admin", "password": "AdminPass123"})
        self.assertEqual(status, 200)
        admin_token = admin_login["data"]["access_token"]
        self.assertEqual(admin_login["data"]["user"]["role"], "admin")

        status, ov = self.call("GET", "/api/v1/admin/overview", token=admin_token)
        self.assertEqual(status, 200)
        self.assertEqual(ov["data"]["users"]["pending"], 1)

        status, approved = self.call(
            "POST", f"/api/v1/admin/users/{alice_id}/approve", {"daily_ai_quota": 2}, token=admin_token
        )
        self.assertEqual(status, 200)
        self.assertEqual(approved["data"]["status"], "ACTIVE")

        # 4. Alice logs in -> cannot access admin routes, has isolated profile & check-ins
        status, alice_login = self.call("POST", "/api/v1/auth/login", {"username": "alice", "password": "password123"})
        self.assertEqual(status, 200)
        alice_token = alice_login["data"]["access_token"]

        status, forbidden = self.call("GET", "/api/v1/admin/users", token=alice_token)
        self.assertEqual(status, 403)

        status, alice_prof = self.call("GET", "/api/v1/profile", token=alice_token)
        self.assertEqual(status, 200)
        self.assertEqual(alice_prof["data"]["profile"]["display_name"], "爱丽丝")

        # Admin check-in does NOT leak to Alice
        self.call(
            "POST",
            "/api/v1/checkins/today",
            {"energy_level": 1, "tags": ["熬夜"], "fetch_weather": False},
            token=admin_token,
        )
        status, alice_checkin = self.call("GET", "/api/v1/checkins/today", token=alice_token)
        self.assertEqual(status, 200)
        self.assertIsNone(alice_checkin["data"]["checkin"])

        # 5. AI daily quota enforcement: 2 real calls pass, cache hit is free, 3rd real call -> 429
        cfg = LLMConfig(base_url=f"http://127.0.0.1:{self.llm_port}/v1", api_key="sk-test", model="deepseek-flash")
        provider = CachedModelProvider(OpenAICompatibleProvider(cfg), ttl_sec=3600)
        with user_scope(alice_id):
            provider.invoke("decision_card_polish", {"q": 1})
            provider.invoke("decision_card_polish", {"q": 1})  # cache hit -> free!
            provider.invoke("decision_card_polish", {"q": 2})
            with self.assertRaises(ApiError) as quota_err:
                provider.invoke("decision_card_polish", {"q": 3})
            self.assertEqual(quota_err.exception.code, "AI_QUOTA_EXCEEDED")
            self.assertEqual(quota_err.exception.status, 429)

        status, me = self.call("GET", "/api/v1/auth/me", token=alice_token)
        self.assertEqual(me["data"]["quota"]["used_today"], 2)
        self.assertEqual(me["data"]["quota"]["remaining_today"], 0)
        self.assertEqual(me["data"]["quota"]["cache_hits_today"], 1)

        # 6. Admin disables Alice -> Alice's active session is immediately revoked (401)
        status, disabled = self.call(
            "PATCH", f"/api/v1/admin/users/{alice_id}", {"status": "DISABLED"}, token=admin_token
        )
        self.assertEqual(status, 200)
        status, revoked = self.call("GET", "/api/v1/auth/me", token=alice_token)
        self.assertEqual(status, 401)

    def test_cloud_mode_rejects_static_api_token_and_admin_password_rotation_revokes_sessions(self):
        from app.application.auth.service import AuthService
        from app.config import ServerConfig

        with patch.dict(
            os.environ,
            {
                "NUTRIPULSE_MODE": "cloud",
                "NUTRIPULSE_API_TOKEN": "b" * 32,
                "NUTRIPULSE_ADMIN_PASSWORD": "AdminPass123",
            },
            clear=False,
        ):
            cloud_server = NutriPulseServer(("127.0.0.1", 0), config=ServerConfig.from_env())
            cloud_port = cloud_server.server_address[1]
            cloud_thread = threading.Thread(target=cloud_server.serve_forever, daemon=True)
            cloud_thread.start()
            try:
                def call_cloud(method: str, path: str, body: dict | None = None, token: str | None = None):
                    conn = http.client.HTTPConnection("127.0.0.1", cloud_port, timeout=5)
                    headers = {}
                    raw = None
                    if token:
                        headers["Authorization"] = f"Bearer {token}"
                    if body is not None:
                        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                        headers["Content-Type"] = "application/json"
                    conn.request(method, path, body=raw, headers=headers)
                    resp = conn.getresponse()
                    return resp.status, json.loads(resp.read().decode("utf-8"))

                # Static NUTRIPULSE_API_TOKEN must NOT bypass login in cloud mode
                status, err = call_cloud("GET", "/api/v1/profile", token="b" * 32)
                self.assertEqual(status, 401)
                self.assertEqual(err["code"], "UNAUTHORIZED")

                # Real session login works
                status, login = call_cloud("POST", "/api/v1/auth/login", {"username": "admin", "password": "AdminPass123"})
                self.assertEqual(status, 200)
                old_session = login["data"]["access_token"]
                status, _ = call_cloud("GET", "/api/v1/auth/me", token=old_session)
                self.assertEqual(status, 200)

                # Rotating NUTRIPULSE_ADMIN_PASSWORD updates DB hash and revokes existing admin sessions
                with patch.dict(os.environ, {"NUTRIPULSE_ADMIN_PASSWORD": "NewStrongPass!99"}, clear=False):
                    AuthService().ensure_default_admin()
                status, _ = call_cloud("GET", "/api/v1/auth/me", token=old_session)
                self.assertEqual(status, 401)
                status, _ = call_cloud("POST", "/api/v1/auth/login", {"username": "admin", "password": "AdminPass123"})
                self.assertEqual(status, 401)
                status, relogin = call_cloud("POST", "/api/v1/auth/login", {"username": "admin", "password": "NewStrongPass!99"})
                self.assertEqual(status, 200)
                self.assertTrue(relogin["data"]["access_token"])
            finally:
                cloud_server.shutdown()
                cloud_server.server_close()
                cloud_thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
