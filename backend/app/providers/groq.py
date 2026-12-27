from typing import Any

from app.providers.base import ProviderRequest
from app.providers.compatible import CompatibleProvider
from app.routing.reasoning import effective_effort


class GroqProvider(CompatibleProvider):
    """Groq OpenAI-compatible endpoint; usage extensions normalize in the transport."""

    def payload(self, request: ProviderRequest, *, stream: bool) -> dict[str, Any]:
        payload = super().payload(request, stream=stream)
        effort = effective_effort(request.chat, "groq", request.upstream_model)
        if effort is not None:
            payload["reasoning_effort"] = effort
        return payload
