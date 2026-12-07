from collections.abc import AsyncGenerator
from contextlib import aclosing

from app.core.errors import GatewayError
from app.providers.base import LLMProvider, ProviderRequest
from app.providers.errors import ProviderUnavailable
from app.providers.mock import FAILURES
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest, NormalizedChunk, NormalizedResponse


class Gateway:
    def __init__(self, models: ModelRegistry, providers: dict[str, LLMProvider]) -> None:
        self.models = models
        self.providers = providers

    def resolve(
        self, chat: ChatRequest, mock_failure: str | None
    ) -> tuple[LLMProvider, ProviderRequest]:
        suffix = None
        try:
            model = self.models.resolve(chat.model)
        except KeyError as exc:
            name, separator, suffix = chat.model.rpartition(":")
            if not separator or suffix not in FAILURES:
                raise GatewayError(
                    404, "The requested model does not exist.", "model_not_found"
                ) from exc
            try:
                model = self.models.resolve(name)
            except KeyError as nested:
                raise GatewayError(
                    404, "The requested model does not exist.", "model_not_found"
                ) from nested
            if model.provider != "mock":
                raise GatewayError(
                    404, "The requested model does not exist.", "model_not_found"
                ) from exc
        provider = self.providers.get(model.provider)
        if provider is None:
            raise ProviderUnavailable()
        failure = (mock_failure or suffix) if model.provider == "mock" else None
        return provider, ProviderRequest(chat, model.upstream_model, failure)

    async def complete(
        self, chat: ChatRequest, mock_failure: str | None = None
    ) -> NormalizedResponse:
        provider, request = self.resolve(chat, mock_failure)
        response = await provider.complete(request)
        return response.model_copy(update={"model": chat.model})

    async def stream(
        self, chat: ChatRequest, mock_failure: str | None = None
    ) -> AsyncGenerator[NormalizedChunk, None]:
        provider, request = self.resolve(chat, mock_failure)
        async with aclosing(provider.stream(request)) as chunks:
            async for chunk in chunks:
                yield chunk.model_copy(update={"model": chat.model})
