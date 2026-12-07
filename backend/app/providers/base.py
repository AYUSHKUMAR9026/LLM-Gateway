from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from dataclasses import dataclass

from app.schemas.chat import ChatRequest, NormalizedChunk, NormalizedResponse


@dataclass(frozen=True)
class ProviderRequest:
    chat: ChatRequest
    upstream_model: str
    mock_failure: str | None = None
    attempt_number: int = 1


class LLMProvider(ABC):
    @abstractmethod
    async def complete(self, request: ProviderRequest) -> NormalizedResponse:
        """Return one normalized completion. Never retry here."""

    @abstractmethod
    def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        """Yield normalized chunks; close upstream resources on cancellation/close."""
