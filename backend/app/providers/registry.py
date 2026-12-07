import httpx

from app.core.config import Settings
from app.providers.base import LLMProvider
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.providers.mock import MockProvider
from app.providers.openai import OpenAIProvider


def build_providers(settings: Settings, client: httpx.AsyncClient) -> dict[str, LLMProvider]:
    providers: dict[str, LLMProvider] = {"mock": MockProvider(settings.mock_latency_ms)}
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
    return providers
