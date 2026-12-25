import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api.http import NutriPulseServer
from app.config import ServerConfig, load_dotenv
from app.infrastructure.db.database import migrate
from app.infrastructure.db.seed import seed


class CloudConfigTest(unittest.TestCase):
    def test_dotenv_loads_missing_keys_without_overriding_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "# comment\n"
                "TEST_DOTENV_A=hello\n"
                "TEST_DOTENV_B='quoted world'\n"
                "TEST_DOTENV_EXISTING=from_file\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"TEST_DOTENV_EXISTING": "from_env"}, clear=False):
                os.environ.pop("TEST_DOTENV_A", None)
                os.environ.pop("TEST_DOTENV_B", None)
                self.assertTrue(load_dotenv(env_file))
                self.assertEqual(os.environ["TEST_DOTENV_A"], "hello")
                self.assertEqual(os.environ["TEST_DOTENV_B"], "quoted world")
                self.assertEqual(os.environ["TEST_DOTENV_EXISTING"], "from_env")

    def test_cloud_mode_allows_wildcard_bind_with_strong_token(self):
        with patch.dict(
            os.environ,
            {
                "NUTRIPULSE_MODE": "cloud",
                "NUTRIPULSE_HOST": "0.0.0.0",
                "NUTRIPULSE_API_TOKEN": "a" * 32,
            },
            clear=False,
        ):
            cfg = ServerConfig.from_env()
            self.assertTrue(cfg.is_cloud)
            self.assertEqual(cfg.host, "0.0.0.0")
            cfg.validate()

    def test_cloud_mode_rejects_short_token(self):
        with patch.dict(
            os.environ,
            {
                "NUTRIPULSE_MODE": "cloud",
                "NUTRIPULSE_HOST": "0.0.0.0",
                "NUTRIPULSE_API_TOKEN": "too-short",
            },
            clear=False,
        ):
            cfg = ServerConfig.from_env()
            with self.assertRaises(RuntimeError):
                cfg.validate()

    def test_cors_preflight_and_health_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "test.sqlite3")
            with patch.dict(
                os.environ,
                {
                    "NUTRIPULSE_DB": db_path,
                    "NUTRIPULSE_MODE": "cloud",
                    "NUTRIPULSE_API_TOKEN": "x" * 32,
                },
                clear=False,
            ):
                migrate()
                seed()
                cfg = ServerConfig.from_env()
                server = NutriPulseServer(("127.0.0.1", 0), config=cfg)
                port = server.server_address[1]
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("OPTIONS", "/api/v1/health", headers={"Origin": "http://localhost:8080"})
                    resp = conn.getresponse()
                    resp.read()
                    self.assertEqual(resp.status, 204)
                    self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "http://localhost:8080")
                    self.assertIn("Idempotency-Key", resp.getheader("Access-Control-Allow-Headers") or "")

                    conn.request("GET", "/api/v1/health", headers={"Origin": "http://localhost:8080"})
                    resp2 = conn.getresponse()
                    payload = json.loads(resp2.read().decode("utf-8"))
                    self.assertEqual(resp2.status, 200)
                    self.assertEqual(payload["data"]["status"], "ok")
                    self.assertEqual(payload["data"]["mode"], "cloud")
                    self.assertEqual(resp2.getheader("Access-Control-Allow-Origin"), "http://localhost:8080")
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
