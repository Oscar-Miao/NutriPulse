"""OpenAI-compatible ModelProvider supporting text LLMs and multimodal VLMs."""
from __future__ import annotations

import http.client
import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.infrastructure.agent.operation import AgentOperation
from app.infrastructure.agent.provider import ModelProvider
from app.infrastructure.agent.sharing import SharingLease, sharing_enabled
from app.infrastructure.llm.prompts import PromptRegistry
from app.shared.errors import ApiError


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    vlm_base_url: str = ""
    vlm_api_key: str = ""
    vlm_model: str = ""
    timeout_sec: int = 45
    cache_ttl_sec: int = 86400

    @classmethod
    def from_env(cls) -> "LLMConfig":
        base_url = os.environ.get("NUTRIPULSE_LLM_BASE_URL", "").strip().rstrip("/")
        api_key = os.environ.get("NUTRIPULSE_LLM_API_KEY", "").strip()
        model = os.environ.get("NUTRIPULSE_LLM_MODEL", "").strip() or "gpt-4o-mini"
        vlm_base_url = os.environ.get("NUTRIPULSE_VLM_BASE_URL", "").strip().rstrip("/") or base_url
        vlm_api_key = os.environ.get("NUTRIPULSE_VLM_API_KEY", "").strip() or api_key
        vlm_model = os.environ.get("NUTRIPULSE_VLM_MODEL", "").strip() or model
        try:
            timeout_sec = max(5, min(120, int(os.environ.get("NUTRIPULSE_LLM_TIMEOUT_SEC", "45"))))
        except ValueError:
            timeout_sec = 45
        try:
            cache_ttl_sec = max(0, int(os.environ.get("NUTRIPULSE_LLM_CACHE_TTL_SEC", "86400")))
        except ValueError:
            cache_ttl_sec = 86400
        return cls(
            base_url=base_url,
            api_key=api_key,
            model=model,
            vlm_base_url=vlm_base_url,
            vlm_api_key=vlm_api_key,
            vlm_model=vlm_model,
            timeout_sec=timeout_sec,
            cache_ttl_sec=cache_ttl_sec,
        )

    @property
    def has_credentials(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    def endpoint_for(self, agent_type: str) -> tuple[str, str, str]:
        if agent_type == "food_vision":
            base, key, model = self.vlm_base_url, self.vlm_api_key, self.vlm_model
        else:
            base, key, model = self.base_url, self.api_key, self.model
        if base.endswith("/chat/completions"):
            url = base
        elif base.endswith("/v1"):
            url = f"{base}/chat/completions"
        else:
            url = f"{base}/chat/completions"
        return url, key, model


class OpenAICompatibleProvider(ModelProvider):
    """Concrete ModelProvider targeting any OpenAI-compatible /chat/completions API."""

    def __init__(self, config: LLMConfig | None = None, *, require_sharing: bool = True):
        self._explicit_config = config
        self._require_sharing = require_sharing

    def config(self) -> LLMConfig:
        return self._explicit_config if self._explicit_config is not None else LLMConfig.from_env()

    def model_name(self, agent_type: str) -> str:
        _, _, model = self.config().endpoint_for(agent_type)
        return model

    def configured(self) -> bool:
        cfg = self.config()
        if not cfg.has_credentials:
            return False
        return sharing_enabled() if self._require_sharing else True

    def _post_chat(
        self,
        url: str,
        api_key: str,
        body_dict: dict,
        timeout: int,
        operation: AgentOperation | None,
    ) -> tuple[int, bytes]:
        parsed = urlsplit(url)
        if parsed.scheme not in ("https", "http"):
            raise ApiError("AGENT_CONFIGURATION_ERROR", "LLM 地址协议无效", 503)
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "host.docker.internal"):
            raise ApiError("AGENT_CONFIGURATION_ERROR", "非本机 LLM 地址必须使用 HTTPS", 503)

        body = json.dumps(body_dict, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "NutriPulse/2.0",
        }
        conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        connection = conn_cls(parsed.hostname, parsed.port, timeout=timeout)

        def _execute() -> tuple[int, bytes]:
            try:
                if operation:
                    operation.check()
                connection.connect()
                if sharing_ctx is not None:
                    sharing_ctx.bind(connection.sock)
                if operation:
                    operation.bind(connection.sock)
                path = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
                connection.request("POST", path, body, headers)
                with connection.getresponse() as response:
                    raw = response.read(2 * 1024 * 1024 + 1)
                    if sharing_ctx is not None:
                        sharing_ctx.check()
                    if operation:
                        operation.check()
                    return response.status, raw
            except TimeoutError as error:
                if sharing_ctx is not None:
                    sharing_ctx.check()
                if operation:
                    operation.check()
                raise ApiError("AGENT_TIMEOUT", "大模型响应超时，请重试", 504) from error
            except (OSError, http.client.HTTPException) as error:
                if sharing_ctx is not None:
                    sharing_ctx.check()
                if operation:
                    operation.check()
                raise ApiError("AGENT_UNAVAILABLE", "大模型服务暂不可用，请稍后重试", 503) from error
            finally:
                if operation:
                    operation.unbind()
                connection.close()

        if self._require_sharing:
            with SharingLease() as lease:
                sharing_ctx = lease
                return _execute()
        sharing_ctx = None
        return _execute()

    def invoke(
        self,
        agent_type: str,
        payload: dict,
        timeout: int | None = None,
        *,
        operation: AgentOperation | None = None,
    ) -> dict:
        cfg = self.config()
        if not cfg.has_credentials:
            raise ApiError("AGENT_UNAVAILABLE", "尚未配置 OpenAI 兼容大模型 API", 503)

        from app.application.auth.service import QuotaService
        QuotaService().check_and_consume()

        url, api_key, model = cfg.endpoint_for(agent_type)
        eff_timeout = timeout or cfg.timeout_sec
        messages = PromptRegistry.build_messages(agent_type, payload)

        request_body = {
            "model": model,
            "messages": messages,
            "temperature": 0.2 if agent_type != "decision_card_polish" else 0.4,
            "max_tokens": 1400,
            "response_format": {"type": "json_object"},
        }

        def _extract_from_response(resp_status: int, resp_raw: bytes) -> dict:
            if not 200 <= resp_status < 300:
                raise ApiError("AGENT_UNAVAILABLE", f"大模型服务返回 HTTP {resp_status}", 503)
            if len(resp_raw) > 2 * 1024 * 1024:
                raise ApiError("AGENT_INVALID_RESPONSE", "模型响应过大", 502)
            try:
                envelope = json.loads(resp_raw.decode("utf-8"))
                choices = envelope.get("choices") or []
                message = choices[0]["message"]
                content = message.get("content") or ""
            except (UnicodeError, ValueError, KeyError, IndexError, TypeError) as error:
                raise ApiError("AGENT_INVALID_RESPONSE", "模型响应协议格式异常", 502) from error
            return PromptRegistry.extract_json(content)

        status, raw = self._post_chat(url, api_key, request_body, eff_timeout, operation)

        # Some OpenAI-compatible gateways/models reject response_format=json_object with HTTP 400.
        used_fallback = False
        if status == 400:
            used_fallback = True
            fallback_body = {k: v for k, v in request_body.items() if k != "response_format"}
            status, raw = self._post_chat(url, api_key, fallback_body, eff_timeout, operation)
            if status == 400 and agent_type == "food_vision":
                raise ApiError(
                    "VLM_NOT_SUPPORTED",
                    "当前云端模型不支持图片多模态识别（请配置视觉模型 VLM），暂可改为手工记餐",
                    503,
                )

        try:
            result = _extract_from_response(status, raw)
        except ApiError as first_error:
            # DeepSeek/OpenAI-compatible models occasionally return empty content under response_format=json_object.
            if first_error.code == "AGENT_INVALID_RESPONSE" and not used_fallback:
                retry_messages = list(messages) + [
                    {"role": "user", "content": "请务必只输出一个合法的 JSON 对象，不要留空或附加说明。"}
                ]
                retry_body = {
                    "model": model,
                    "messages": retry_messages,
                    "temperature": 0.2,
                    "max_tokens": 1800,
                }
                retry_status, retry_raw = self._post_chat(url, api_key, retry_body, eff_timeout, operation)
                result = _extract_from_response(retry_status, retry_raw)
            else:
                raise

        if agent_type == "nutrition_diagnosis" and not result.get("model"):
            result["model"] = model
        return result
