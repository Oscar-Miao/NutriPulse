"""Unit tests for OpenAI-compatible provider, prompt extraction, and SQLite cache decorator."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from app.infrastructure.agent import gateway
from app.infrastructure.agent.provider import ModelProvider
from app.infrastructure.db.database import migrate, transaction
from app.infrastructure.db.seed import seed
from app.infrastructure.llm import (
    CachedModelProvider,
    CacheRepository,
    LLMConfig,
    OpenAICompatibleProvider,
    PromptRegistry,
    build_default_provider,
)
from app.shared.errors import ApiError
from app.shared.util import USER_ID


class _FakeOpenAIHandler(BaseHTTPRequestHandler):
    calls: list[dict] = []
    next_content: str = '{"reply":"你好，建议晚餐吃鸡胸肉沙拉","proposal":null}'
    reject_response_format: bool = False

    def log_message(self, format, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).calls.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if type(self).reject_response_format and "response_format" in body:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"error":"response_format not supported"}')
            return
        resp = {
            "id": "chatcmpl-test",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": type(self).next_content}}],
        }
        raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class _CountingProvider(ModelProvider):
    def __init__(self, output: dict):
        self.output = output
        self.calls = 0

    def configured(self) -> bool:
        return True

    def model_name(self, agent_type: str) -> str:
        return "mock-model-v1"

    def invoke(self, agent_type: str, payload: dict, timeout: int = 45, *, operation=None) -> dict:
        self.calls += 1
        return dict(self.output)


class LLMProviderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "llm_test.sqlite3")
        self.env_patch = patch.dict(
            os.environ,
            {"NUTRIPULSE_DB": self.db_path, "NUTRIPULSE_AGENT_URL": ""},
            clear=False,
        )
        self.env_patch.start()
        migrate()
        seed()
        with transaction() as db:
            db.execute("UPDATE privacy_settings SET agent_sharing_enabled=1 WHERE user_id=?", (USER_ID,))

        _FakeOpenAIHandler.calls = []
        _FakeOpenAIHandler.reject_response_format = False
        _FakeOpenAIHandler.next_content = '{"reply":"建议今晚吃鸡胸肉沙拉","proposal":null}'
        self.http_server = HTTPServer(("127.0.0.1", 0), _FakeOpenAIHandler)
        self.port = self.http_server.server_address[1]
        self.thread = threading.Thread(target=self.http_server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.http_server.shutdown()
        self.http_server.server_close()
        self.thread.join(timeout=2)
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_prompt_registry_extracts_plain_fenced_and_noisy_json(self):
        self.assertEqual(PromptRegistry.extract_json('{"a": 1}'), {"a": 1})
        self.assertEqual(PromptRegistry.extract_json('```json\n{"ok": true}\n```'), {"ok": True})
        self.assertEqual(PromptRegistry.extract_json('思考完毕：\n{"title":"你好","reason":"原因"}\n以上'), {"title": "你好", "reason": "原因"})
        with self.assertRaises(ApiError):
            PromptRegistry.extract_json("not json at all")

    def test_openai_provider_text_and_vlm_requests_and_fallback_without_response_format(self):
        cfg = LLMConfig(
            base_url=f"http://127.0.0.1:{self.port}/v1",
            api_key="sk-unit-test",
            model="deepseek-flash",
            vlm_base_url=f"http://127.0.0.1:{self.port}/v1",
            vlm_api_key="sk-unit-test",
            vlm_model="vision-model",
        )
        provider = OpenAICompatibleProvider(cfg)
        self.assertTrue(provider.configured())

        _FakeOpenAIHandler.reject_response_format = True
        out = provider.invoke("food_chat", {"messages": [{"role": "user", "content": "晚上吃什么"}], "context": {}})
        self.assertEqual(out["reply"], "建议今晚吃鸡胸肉沙拉")
        self.assertEqual(len(_FakeOpenAIHandler.calls), 2)  # first 400, second retry without response_format
        self.assertEqual(_FakeOpenAIHandler.calls[1]["auth"], "Bearer sk-unit-test")

        _FakeOpenAIHandler.reject_response_format = False
        _FakeOpenAIHandler.next_content = (
            '```json\n{"items":[{"name":"鸡胸肉","estimated_grams":150,"kcal":200,'
            '"carb_g":0,"protein_g":40,"fat_g":4,"confidence":0.9}],"warnings":[]}\n```'
        )
        vision_out = provider.invoke("food_vision", {"image_base64": "AAAA", "mime_type": "image/jpeg"})
        self.assertEqual(vision_out["items"][0]["name"], "鸡胸肉")
        last_body = _FakeOpenAIHandler.calls[-1]["body"]
        self.assertEqual(last_body["model"], "vision-model")
        self.assertEqual(last_body["messages"][1]["content"][1]["type"], "image_url")

    def test_openai_provider_retries_when_json_mode_returns_empty_content(self):
        cfg = LLMConfig(
            base_url=f"http://127.0.0.1:{self.port}/v1",
            api_key="sk-unit-test",
            model="deepseek-chat",
        )
        provider = OpenAICompatibleProvider(cfg)
        orig_post = _FakeOpenAIHandler.do_POST

        def _empty_then_valid(handler):
            length = int(handler.headers.get("Content-Length", "0"))
            body = json.loads(handler.rfile.read(length).decode("utf-8"))
            _FakeOpenAIHandler.calls.append({"path": handler.path, "auth": handler.headers.get("Authorization"), "body": body})
            content = "" if "response_format" in body else '{"reply":"重试后成功返回","proposal":null}'
            raw = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}, ensure_ascii=False).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(raw)))
            handler.end_headers()
            handler.wfile.write(raw)

        _FakeOpenAIHandler.do_POST = _empty_then_valid
        try:
            out = provider.invoke("food_chat", {"messages": [{"role": "user", "content": "推荐高蛋白晚餐"}], "context": {}})
            self.assertEqual(out["reply"], "重试后成功返回")
            self.assertEqual(len(_FakeOpenAIHandler.calls), 2)
            self.assertIn("response_format", _FakeOpenAIHandler.calls[0]["body"])
            self.assertNotIn("response_format", _FakeOpenAIHandler.calls[1]["body"])
        finally:
            _FakeOpenAIHandler.do_POST = orig_post

    def test_cached_model_provider_hits_sqlite_cache_and_tracks_stats(self):
        inner = _CountingProvider({"title": "弹性休整", "reason": "今天太累先拉伸"})
        cached = CachedModelProvider(inner, repository=CacheRepository(), ttl_sec=3600)

        first = cached.invoke("decision_card_polish", {"rule_id": "R4", "day": "2026-12-24"})
        self.assertFalse(cached.last_cache_hit)
        self.assertEqual(inner.calls, 1)

        second = cached.invoke("decision_card_polish", {"day": "2026-12-24", "rule_id": "R4"})
        self.assertTrue(cached.last_cache_hit)
        self.assertEqual(inner.calls, 1)
        self.assertEqual(first, second)

        stats = cached.repository.stats()
        self.assertEqual(stats["entries"], 1)
        self.assertEqual(stats["hits"], 1)
        self.assertGreater(stats["estimated_hit_rate"], 0.49)

    def test_gateway_delegates_to_openai_provider_and_respects_sharing_toggle(self):
        with patch.dict(
            os.environ,
            {
                "NUTRIPULSE_AGENT_URL": "",
                "NUTRIPULSE_LLM_BASE_URL": f"http://127.0.0.1:{self.port}/v1",
                "NUTRIPULSE_LLM_API_KEY": "sk-test-key",
                "NUTRIPULSE_LLM_MODEL": "deepseek-flash",
                "NUTRIPULSE_LLM_CACHE_TTL_SEC": "3600",
            },
            clear=False,
        ):
            self.assertTrue(gateway.configured())
            self.assertIsInstance(build_default_provider(), CachedModelProvider)
            res = gateway.invoke("food_chat", {"messages": [{"role": "user", "content": "推荐晚餐"}], "context": {}})
            self.assertIn("reply", res)
            # Second identical call hits SQLite cache without hitting upstream again
            before = len(_FakeOpenAIHandler.calls)
            res2 = gateway.invoke("food_chat", {"messages": [{"role": "user", "content": "推荐晚餐"}], "context": {}})
            self.assertEqual(len(_FakeOpenAIHandler.calls), before)
            self.assertEqual(res, res2)

            # Disabling sharing blocks calls
            with transaction() as db:
                db.execute("UPDATE privacy_settings SET agent_sharing_enabled=0 WHERE user_id=?", (USER_ID,))
            self.assertFalse(gateway.configured())


if __name__ == "__main__":
    unittest.main()
