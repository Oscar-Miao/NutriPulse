"""LLM infrastructure package: OpenAI-compatible adapter, prompt registry, and SQLite cache."""
from __future__ import annotations

import os

from app.infrastructure.agent.provider import GatewayProvider, ModelProvider
from app.infrastructure.llm.cache import CachedModelProvider, CacheRepository
from app.infrastructure.llm.openai_provider import LLMConfig, OpenAICompatibleProvider
from app.infrastructure.llm.prompts import PromptRegistry


def build_default_provider(*, use_cache: bool = True) -> ModelProvider:
    """Resolve active ModelProvider: legacy gateway URL takes precedence when explicitly set."""
    if os.environ.get("NUTRIPULSE_AGENT_URL", "").strip():
        return GatewayProvider()
    cfg = LLMConfig.from_env()
    if cfg.has_credentials:
        provider: ModelProvider = OpenAICompatibleProvider(cfg)
        if use_cache and cfg.cache_ttl_sec > 0:
            return CachedModelProvider(provider, ttl_sec=cfg.cache_ttl_sec)
        return provider
    return GatewayProvider()


__all__ = [
    "LLMConfig",
    "PromptRegistry",
    "OpenAICompatibleProvider",
    "CacheRepository",
    "CachedModelProvider",
    "build_default_provider",
]
