"""模型服务接口与网关适配器（报告 16.5「与 OO 系统的接口设计」）。

应用层只依赖 `ModelProvider` 抽象；当前唯一实现 `GatewayProvider` 把调用转发给
已配置的联网 Agent 网关（`gateway.invoke`）。将来接入本地 Ollama 只需新增一个
实现类并在装配处替换，不改调用方（依赖倒置）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from app.infrastructure.agent import gateway


class ModelProvider(ABC):
    @abstractmethod
    def configured(self) -> bool:
        """是否已配置可用的模型服务。"""

    @abstractmethod
    def invoke(self, agent_type: str, payload: dict, timeout: int = 45, *,
               operation=None) -> dict:
        """按协议调用模型服务并返回业务 JSON。"""


class GatewayProvider(ModelProvider):
    def configured(self) -> bool:
        return gateway.configured()

    def invoke(self, agent_type: str, payload: dict, timeout: int = 45, *,
               operation=None) -> dict:
        return gateway.invoke(agent_type, payload, timeout, operation=operation)
