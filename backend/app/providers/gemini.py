from typing import Any

from app.providers.base import ProviderRequest
from app.providers.compatible import CompatibleProvider


class GeminiProvider(CompatibleProvider):
    """Google's compatibility endpoint translates system messages and finish reasons."""

    def payload(self, request: ProviderRequest, *, stream: bool) -> dict[str, Any]:
        payload = super().payload(request, stream=stream)
        # The compatibility endpoint understands system; normalize developer instructions.
        payload["messages"] = [
            {"role": "system" if m.role == "developer" else m.role, "content": m.content}
            for m in request.chat.messages
        ]
        if (
            request.upstream_model == "gemini-3.8-flash"
            and request.chat.reasoning_effort is not None
        ):
            payload["reasoning_effort"] = request.chat.reasoning_effort
        return payload
