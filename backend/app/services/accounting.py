import asyncio
import logging
import time
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.core.auth import AuthContext
from app.core.errors import GatewayError
from app.providers.errors import ProviderError
from app.registry.models import ModelEntry
from app.schemas.chat import ChatRequest, NormalizedChunk, NormalizedResponse, Usage
from app.services.cost import calculate_cost, estimate_usage
from app.services.executor import ExecutionReport
from app.services.limits import Admission, LimitService
from app.services.usage_logger import UsageLogger


class RequestAccounting:
    def __init__(
        self,
        writer: UsageLogger,
        context: AuthContext,
        request_id: UUID,
        request: ChatRequest,
        started_at: float | None = None,
        created_at: datetime | None = None,
    ) -> None:
        self.writer, self.context, self.id, self.request = writer, context, request_id, request
        self.started = started_at if started_at is not None else time.perf_counter()
        self.created_at = created_at if created_at is not None else datetime.now(UTC)
        self.execution: ExecutionReport | None = None
        self.model: ModelEntry | None = None
        self.usage: Usage | None = None
        self.generated_bytes = 0
        self.ttft: Decimal | None = None
        self.response_body: dict[str, Any] | None = None
        self.chunks: list[dict[str, Any]] = []
        self.response_started = False
        self.finished = False
        self.admission: Admission | None = None
        self.limits: LimitService | None = None
        self.partial_usage = False
        self.defer_reconcile = False
        self.error: BaseException | None = None
        self._settle_lock = asyncio.Lock()

    async def settle(self) -> None:
        async with self._settle_lock:
            if self.finished:
                return
            try:
                await self.reconcile(self.error)
            finally:
                self.finish(self.error)

    async def reconcile(self, error: BaseException | None) -> None:
        if self.admission is None or self.limits is None:
            return
        usage = self.usage
        self.partial_usage = error is not None and self.request.stream and self.generated_bytes > 0
        if self.partial_usage:
            prompt = estimate_usage(self.request, "").prompt_tokens
            completion = (self.generated_bytes + 3) // 4
            usage = Usage(
                prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
            )
            self.usage = usage
        elif error is not None:
            usage = Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0)
        elif usage is None:
            prompt = estimate_usage(self.request, "").prompt_tokens
            completion = (self.generated_bytes + 3) // 4
            usage = Usage(
                prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
            )
        model = self.execution.final_target if self.execution else self.model
        cost = calculate_cost(
            usage.prompt_tokens,
            usage.completion_tokens,
            model.input_price_per_1m if model else Decimal(0),
            model.output_price_per_1m if model else Decimal(0),
        )
        await self.limits.finish(self.admission, usage.total_tokens, cost)

    def chunk(self, chunk: NormalizedChunk) -> None:
        if chunk.usage is not None:
            self.usage = chunk.usage
        for choice in chunk.choices:
            content = choice.delta.content or ""
            self.generated_bytes += len(content.encode("utf-8"))
            if content and self.ttft is None:
                self.ttft = Decimal(str((time.perf_counter() - self.started) * 1000))
        if self.writer.settings.log_request_bodies:
            self.chunks.append(chunk.model_dump(mode="json"))

    def response(self, response: NormalizedResponse) -> None:
        self.usage = response.usage
        if self.writer.settings.log_request_bodies:
            self.response_body = response.model_dump(mode="json")

    def finish(self, error: BaseException | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        try:
            self._finish(error)
        except Exception:
            self.writer.failed_records += 1
            logging.getLogger("gateway").warning("usage_record_failed")

    def _finish(self, error: BaseException | None) -> None:
        status, error_type = 200, None
        if isinstance(error, (asyncio.CancelledError, GeneratorExit)):
            status, error_type = 499, "client_disconnected"
        elif isinstance(error, ProviderError):
            status, error_type = error.status_code, error.code
        elif isinstance(error, GatewayError):
            status, error_type = error.status, error.code
        elif error is not None:
            status, error_type = 500, "internal_error"
        if error is not None and not self.partial_usage:
            self.usage = Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0)
        estimated = error is not None or self.usage is None
        if self.usage is None:
            prompt = estimate_usage(self.request, "").prompt_tokens
            completion = (self.generated_bytes + 3) // 4
            self.usage = Usage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=prompt + completion,
            )
        if self.execution is not None and self.execution.final_target is not None:
            self.model = self.execution.final_target
        model = self.model
        input_price = model.input_price_per_1m if model else Decimal(0)
        output_price = model.output_price_per_1m if model else Decimal(0)
        bodies = self.writer.settings.log_request_bodies
        if bodies and self.request.stream:
            self.response_body = {"chunks": self.chunks}
        self.writer.submit(
            {
                "id": self.id,
                "attempts": self.execution.total_attempts if self.execution else 0,
                "fallback_used": self.execution.fallback_used if self.execution else False,
                "attempt_rows": [asdict(a) for a in self.execution.attempts]
                if self.execution
                else [],
                "tenant_id": self.context.tenant_id,
                "api_key_id": self.context.api_key_id,
                "requested_model": self.request.model,
                "resolved_model": model.name if model else None,
                "provider": model.provider if model else None,
                "upstream_model": model.upstream_model if model else None,
                "deployment_id": model.deployment_id if model else None,
                "status": "error" if error is not None else "success",
                "error_type": error_type,
                "http_status": 200 if self.response_started else status,
                **self.usage.model_dump(),
                "usage_estimated": estimated,
                "input_price_per_million": input_price,
                "output_price_per_million": output_price,
                "cost": calculate_cost(
                    self.usage.prompt_tokens,
                    self.usage.completion_tokens,
                    input_price,
                    output_price,
                ),
                "latency_ms": Decimal(str((time.perf_counter() - self.started) * 1000)),
                "time_to_first_token_ms": self.ttft,
                "stream": self.request.stream,
                "cache_status": None,
                "created_at": self.created_at,
                "request_body": self.request.model_dump(mode="json") if bodies else None,
                "response_body": self.response_body if bodies else None,
            }
        )
