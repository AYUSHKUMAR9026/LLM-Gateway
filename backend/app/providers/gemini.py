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
        return payload
