from collections.abc import AsyncGenerator
from contextlib import aclosing

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.providers.base import LLMProvider
from app.providers.mock import valid_script
from app.registry.models import ModelEntry, ModelRegistry
from app.schemas.chat import ChatRequest, NormalizedChunk, NormalizedResponse
from app.services.accounting import RequestAccounting
from app.services.auth import model_allowed
from app.services.executor import (
    CandidateSelector,
    ExecutionReport,
    Executor,
    StaticFallbackSelector,
)


class Gateway:
    def __init__(
        self,
        models: ModelRegistry,
        providers: dict[str, LLMProvider],
        settings: Settings | None = None,
        *,
        selector: CandidateSelector | None = None,
        executor: Executor | None = None,
    ) -> None:
        self.models = models
        self.providers = providers
        self.selector = selector or StaticFallbackSelector(models)
        self.executor = executor or Executor(providers, settings or Settings())

    def _model(self, name: str) -> ModelEntry:
        # Disabled primaries remain addressable for their configured fallback chain.
        for model in self.models.models:
            if name in (model.name, f"{model.provider}/{model.upstream_model}"):
                return model
        raise KeyError(name)

    def resolve(
        self,
        chat: ChatRequest,
        mock_failure: str | None,
        context: AuthContext | None = None,
        accounting: RequestAccounting | None = None,
    ) -> tuple[ModelEntry, str | None]:
        suffix = None
        try:
            model = self._model(chat.model)
        except KeyError as exc:
            name, separator, suffix = chat.model.rpartition(":")
            if not separator or not valid_script(suffix):
                raise GatewayError(
                    404, "The requested model does not exist.", "model_not_found"
                ) from exc
            try:
                model = self._model(name)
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
        failure = (mock_failure or suffix) if model.provider == "mock" else None
        return model, failure

    async def complete(
        self,
        chat: ChatRequest,
        mock_failure: str | None = None,
        *,
        context: AuthContext | None = None,
        accounting: RequestAccounting | None = None,
        report: ExecutionReport | None = None,
    ) -> NormalizedResponse:
        error: BaseException | None = None
        try:
            model, failure = self.resolve(chat, mock_failure, context, accounting)
            report = report if report is not None else ExecutionReport()
            if accounting is not None:
                accounting.execution = report
            async with aclosing(
                self.executor.execute(
                    chat.model_copy(update={"stream": False}),
                    self.selector.select(chat, model),
                    report,
                    context=context,
                    mock_failure=failure,
                )
            ) as results:
                response = await anext(results)
                assert isinstance(response, NormalizedResponse)
                # Exhaust the generator to finalize timing before accounting.
                try:
                    await anext(results)
                except StopAsyncIteration:
                    pass
            if accounting is not None:
                accounting.model = report.final_target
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
        report: ExecutionReport | None = None,
    ) -> AsyncGenerator[NormalizedChunk, None]:
        error: BaseException | None = None
        try:
            model, failure = self.resolve(chat, mock_failure, context, accounting)
            report = report if report is not None else ExecutionReport()
            if accounting is not None:
                accounting.execution = report
            async with aclosing(
                self.executor.execute(
                    chat.model_copy(update={"stream": True}),
                    self.selector.select(chat, model),
                    report,
                    context=context,
                    mock_failure=failure,
                )
            ) as chunks:
                async for chunk in chunks:
                    assert isinstance(chunk, NormalizedChunk)
                    if accounting is not None:
                        accounting.model = report.final_target
                        accounting.chunk(chunk)
                    yield chunk.model_copy(update={"model": chat.model})
        except BaseException as exc:
            error = exc
            raise
        finally:
            if accounting is not None:
                accounting.finish(error)
