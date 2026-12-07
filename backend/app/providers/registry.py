import logging
import os

import httpx

from app.core.config import Settings
from app.providers.base import LLMProvider
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.providers.mock import MockProvider
from app.providers.openai import OpenAIProvider
from app.registry.models import ModelRegistry


def build_providers(
    settings: Settings, client: httpx.AsyncClient, registry: ModelRegistry | None = None
) -> dict[str, LLMProvider]:
    providers: dict[str, LLMProvider] = (
        {"mock": MockProvider(settings.mock_latency_ms)} if settings.mock_enabled else {}
    )
    for name, adapter in (
        ("openai", OpenAIProvider),
        ("groq", GroqProvider),
        ("gemini", GeminiProvider),
    ):
        key = getattr(settings, f"{name}_api_key")
        if key and key.get_secret_value().strip():
            providers[name] = adapter(
                client=client,
                api_key=key.get_secret_value(),
                base_url=getattr(settings, f"{name}_base_url"),
                connect_timeout=getattr(settings, f"{name}_connect_timeout"),
                read_timeout=getattr(settings, f"{name}_read_timeout"),
            )
    if registry is not None:
        adapters = {"openai": OpenAIProvider, "groq": GroqProvider, "gemini": GeminiProvider}
        for model in registry.models:
            if model.deployments is None:
                continue
            for deployment in model.deployments:
                if deployment.provider == "mock":
                    if not settings.mock_enabled:
                        continue
                    providers["deployment:" + deployment.id] = MockProvider(
                        settings.mock_latency_ms, script=deployment.mock
                    )
                    continue
                key_value = os.getenv(deployment.api_key_env or "", "").strip()
                if not key_value:
                    logging.getLogger("gateway").warning(
                        "deployment_unavailable", extra={"deployment_id": deployment.id}
                    )
                    continue
                name = deployment.provider
                providers["deployment:" + deployment.id] = adapters[name](
                    client=client,
                    api_key=key_value,
                    base_url=deployment.base_url or getattr(settings, f"{name}_base_url"),
                    connect_timeout=getattr(settings, f"{name}_connect_timeout"),
                    read_timeout=getattr(settings, f"{name}_read_timeout"),
                )
    return providers
