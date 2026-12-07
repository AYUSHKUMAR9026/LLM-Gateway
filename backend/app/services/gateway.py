from collections.abc import AsyncGenerator
from contextlib import aclosing

from app.core.auth import AuthContext
from app.core.errors import GatewayError
from app.providers.base import LLMProvider, ProviderRequest
from app.providers.errors import ProviderError, ProviderUnavailable
from app.providers.mock import FAILURES
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest, NormalizedChunk, NormalizedResponse
from app.services.accounting import RequestAccounting
from app.services.auth import model_allowed


class Gateway:
    def __init__(self, models: ModelRegistry, providers: dict[str, LLMProvider]) -> None:
        self.models = models
        self.providers = providers

    def resolve(
        self,
        chat: ChatRequest,
        mock_failure: str | None,
        context: AuthContext | None = None,
        accounting: RequestAccounting | None = None,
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
        if accounting is not None:
            accounting.model = model
        if context is not None and not model_allowed(context, model.name):
            raise GatewayError(
                403, "The requested model is not allowed.", "model_not_allowed", "permission_error"
            )
        provider = self.providers.get(model.provider)
        if provider is None:
            raise ProviderUnavailable()
        failure = (mock_failure or suffix) if model.provider == "mock" else None
        return provider, ProviderRequest(chat, model.upstream_model, failure)

    async def complete(
        self,
        chat: ChatRequest,
        mock_failure: str | None = None,
        *,
        context: AuthContext | None = None,
        accounting: RequestAccounting | None = None,
    ) -> NormalizedResponse:
        error: BaseException | None = None
        try:
            provider, request = self.resolve(chat, mock_failure, context, accounting)
            response = await provider.complete(request)
            if accounting is not None:
                accounting.response(response)
            return response.model_copy(update={"model": chat.model})
        except BaseException as exc:
            error = exc
            raise
        finally:
            if accounting is not None:
                accounting.finish(error)

    async def stream(
        self,
        chat: ChatRequest,
        mock_failure: str | None = None,
        *,
        context: AuthContext | None = None,
        accounting: RequestAccounting | None = None,
    ) -> AsyncGenerator[NormalizedChunk, None]:
        error: BaseException | None = None
        try:
            provider, request = self.resolve(chat, mock_failure, context, accounting)
            async with aclosing(provider.stream(request)) as chunks:
                seen = False
                async for chunk in chunks:
                    seen = True
                    if accounting is not None:
                        accounting.chunk(chunk)
                    yield chunk.model_copy(update={"model": chat.model})
                if not seen:
                    raise ProviderError()
        except BaseException as exc:
            error = exc
            raise
        finally:
            if accounting is not None:
                accounting.finish(error)
