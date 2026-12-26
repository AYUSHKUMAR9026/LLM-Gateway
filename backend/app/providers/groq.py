from typing import Any

from app.providers.base import ProviderRequest
from app.providers.compatible import CompatibleProvider


class GroqProvider(CompatibleProvider):
    """Groq OpenAI-compatible endpoint; usage extensions normalize in the transport."""

    def payload(self, request: ProviderRequest, *, stream: bool) -> dict[str, Any]:
        payload = super().payload(request, stream=stream)
        if (
            request.upstream_model in ("openai/gpt-oss-120b", "openai/gpt-oss-20b")
            and request.chat.reasoning_effort is not None
        ):
            payload["reasoning_effort"] = request.chat.reasoning_effort
        return payload
