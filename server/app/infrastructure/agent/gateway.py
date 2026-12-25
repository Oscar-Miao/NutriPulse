from __future__ import annotations

import json
import os
import http.client
from urllib.parse import urlsplit

from app.shared.errors import ApiError
from app.infrastructure.agent.operation import AgentOperation
from app.infrastructure.agent.sharing import SharingLease, sharing_enabled


def configured() -> bool:
    if os.environ.get("NUTRIPULSE_AGENT_URL"):
        return sharing_enabled()
    from app.infrastructure.llm.openai_provider import LLMConfig
    return LLMConfig.from_env().has_credentials and sharing_enabled()


def invoke(agent_type: str, payload: dict, timeout: int = 45, *, operation: AgentOperation | None = None) -> dict:
    """Call configured legacy HTTPS agent gateway, or fall back to OpenAI-compatible LLM provider.

    Request: {"agent_type": "food_vision|food_chat|meal_recommendation|diagnosis|workout_recovery", "input": {...}}
    Response: a JSON object specific to the agent type, documented in server/README.md.
    """
    url = os.environ.get("NUTRIPULSE_AGENT_URL", "")
    if not url:
        from app.infrastructure.llm import build_default_provider
        from app.infrastructure.llm.openai_provider import LLMConfig
        if LLMConfig.from_env().has_credentials:
            return build_default_provider().invoke(agent_type, payload, timeout, operation=operation)
        raise ApiError("AGENT_UNAVAILABLE", "尚未配置联网 Agent 服务", 503)
    if not url.startswith("https://") and not url.startswith("http://127.0.0.1:"):
        raise ApiError("AGENT_CONFIGURATION_ERROR", "Agent 地址必须使用 HTTPS 或本机回环地址", 503)
    body = json.dumps({"agent_type": agent_type, "input": payload}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"}
    token = os.environ.get("NUTRIPULSE_AGENT_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    parsed = urlsplit(url)
    connection_type = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    connection = connection_type(parsed.hostname, parsed.port, timeout=timeout)
    with SharingLease() as sharing:
        try:
            if operation:
                operation.check()
            connection.connect()
            sharing.bind(connection.sock)
            if operation:
                operation.bind(connection.sock)
            path = (parsed.path or '/') + ('?' + parsed.query if parsed.query else '')
            connection.request('POST', path, body, headers)
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise ApiError("AGENT_UNAVAILABLE", "联网 Agent 服务返回错误", 503)
                raw = response.read(2 * 1024 * 1024 + 1)
                sharing.check()
                if operation:
                    operation.check()
        except TimeoutError as error:
            sharing.check()
            if operation:
                operation.check()
            raise ApiError('AGENT_TIMEOUT', '联网 Agent 响应超时，请重试', 504) from error
        except (OSError, http.client.HTTPException) as error:
            sharing.check()
            if operation:
                operation.check()
            raise ApiError("AGENT_UNAVAILABLE", "联网 Agent 服务不可用，请稍后重试", 503) from error
        finally:
            if operation:
                operation.unbind()
            connection.close()
    if len(raw) > 2 * 1024 * 1024:
        raise ApiError("AGENT_INVALID_RESPONSE", "Agent 响应过大", 502)
    try:
        result = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as error:
        raise ApiError("AGENT_INVALID_RESPONSE", "Agent 响应不是有效 JSON", 502) from error
    if not isinstance(result, dict):
        raise ApiError("AGENT_INVALID_RESPONSE", "Agent 响应格式无效", 502)
    return result
