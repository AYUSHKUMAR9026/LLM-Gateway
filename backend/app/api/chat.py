import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Awaitable
from typing import Any, TypeVar

import anyio
from fastapi import APIRouter, Request
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from app.core.errors import GatewayError, error_body
from app.observability.correlation import update
from app.providers.errors import ProviderError
from app.schemas.chat import ChatRequest, NormalizedChunk
from app.services.accounting import RequestAccounting
from app.services.executor import ExecutionReport
from app.services.gateway import Gateway

router = APIRouter()
T = TypeVar("T")


async def first_chunk(
    request: Request, chunks: AsyncGenerator[NormalizedChunk, None]
) -> NormalizedChunk:
    async def next_chunk() -> NormalizedChunk:
        try:
            return await anext(chunks)
        except StopAsyncIteration as exc:
            raise ProviderError() from exc

    return await until_disconnect(request, next_chunk())


async def until_disconnect(request: Request, operation: Awaitable[T]) -> T:
    async def disconnected() -> None:
        while (await request.receive())["type"] != "http.disconnect":
            pass

    next_task = asyncio.ensure_future(operation)
    disconnect_task = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait(
            (next_task, disconnect_task), return_when=asyncio.FIRST_COMPLETED
        )
        if disconnect_task in done:
            raise GatewayError(499, "Client disconnected.", "client_disconnected")
        return next_task.result()
    finally:
        next_task.cancel()
        disconnect_task.cancel()
        with anyio.CancelScope(shield=True):
            await asyncio.gather(next_task, disconnect_task, return_exceptions=True)


class GatewayStreamingResponse(StreamingResponse):
    def __init__(
        self,
        content: AsyncGenerator[str, None],
        chunks: AsyncGenerator[NormalizedChunk, None],
        accounting: RequestAccounting | None = None,
    ) -> None:
        super().__init__(
            content,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self.chunks = chunks
        self.accounting = accounting

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            # Watch disconnects even on ASGI 2.4 servers, where the base response relies on
            # send() failing. An idle upstream may not send another chunk for a long time.
            async with anyio.create_task_group() as tasks:

                async def send_body() -> None:
                    try:
                        if self.accounting is not None:
                            self.accounting.response_started = True
                        await self.stream_response(send)
                    except OSError:
                        pass  # The downstream socket is already closed.
                    finally:
                        tasks.cancel_scope.cancel()

                tasks.start_soon(send_body)
                await self.listen_for_disconnect(receive)
                tasks.cancel_scope.cancel()
        finally:
            # Also closes a primed upstream if the client disconnects before body iteration starts.
            with anyio.CancelScope(shield=True):
                await self.chunks.aclose()
        if self.background is not None:
            await self.background()


def event(data: dict[str, Any]) -> str:
    return "data: " + json.dumps(data, separators=(",", ":")) + "\n\n"


@router.post("/chat/completions", response_model=None)
async def chat_completions(body: ChatRequest, request: Request) -> Response:
    update(model_alias=body.model)
    gateway: Gateway = getattr(request.state, "customer_gateway", request.app.state.gateway)
    failure = request.headers.get("X-Mock-Failure")
    accounting = RequestAccounting(
        request.app.state.usage_logger,
        request.state.auth_context,
        request.state.gateway_request_id,
        body,
        request.state.gateway_started_at,
        request.state.gateway_created_at,
    )
    request.state.accounting = accounting
    accounting.defer_reconcile = not body.stream
    accounting.defer_finish = True
    accounting.cache_control = request.headers.get("X-Gateway-Cache-Control", "")
    accounting.cache_tags = request.headers.get("X-Gateway-Cache-Tags", "")
    accounting.cache_ttl = request.headers.get("X-Gateway-Cache-TTL", "")
    accounting.route_policy_hint = request.headers.get("X-Gateway-Route-Policy", "")
    accounting.route_tier_hint = request.headers.get("X-Gateway-Route-Tier", "")
    accounting.cascade_control = request.headers.get("X-Gateway-Cascade-Control", "")
    report = ExecutionReport(
        budget_seconds=(
            request.app.state.settings.request_deadline_seconds
            - (time.perf_counter() - request.state.gateway_started_at)
        )
    )
    request.state.execution_report = report
    if not body.stream:
        result = await until_disconnect(
            request,
            gateway.complete(
                body,
                failure,
                context=request.state.auth_context,
                accounting=accounting,
                report=report,
            ),
        )
        headers = report.headers()
        headers.update(accounting.quality_headers())
        if body.model == "auto" and accounting.route is not None:
            headers.update(accounting.route_headers())
        if accounting.admission is not None:
            headers.update(accounting.admission.headers)
        if accounting.cache is not None:
            if not accounting.cache.hit and accounting.cache.policy.store:
                from app.services.cache_policy import storable

                exclusion = storable(result, request.app.state.settings.cache_max_entry_bytes)
                if exclusion:
                    headers["X-Gateway-Cache-Storage"] = exclusion
            headers.update(accounting.cache.headers())
        return Response(result.model_dump_json(), media_type="application/json", headers=headers)
    chunks = gateway.stream(
        body, failure, context=request.state.auth_context, accounting=accounting, report=report
    )
    try:
        first = await first_chunk(request, chunks)
    except BaseException:
        with anyio.CancelScope(shield=True):
            await chunks.aclose()
        raise

    async def events() -> AsyncGenerator[str, None]:
        try:
            yield event(first.model_dump(exclude_none=True))
            async for chunk in chunks:
                yield event(chunk.model_dump(exclude_none=True))
        except ProviderError as exc:
            yield event(error_body(exc.message, exc.code))
        except Exception as exc:
            logging.getLogger("gateway").error(
                "stream_error",
                extra={
                    "request_id": request.state.request_id,
                    "exception_type": type(exc).__name__,
                },
            )
            yield event(error_body("An internal server error occurred.", "internal_error"))
        yield "data: [DONE]\n\n"

    response = GatewayStreamingResponse(events(), chunks, accounting)
    response.headers.update(report.headers())
    response.headers.update(accounting.quality_headers())
    if body.model == "auto" and accounting.route is not None:
        response.headers.update(accounting.route_headers())
    if accounting.admission is not None:
        response.headers.update(accounting.admission.headers)
    if accounting.cache is not None:
        response.headers.update(accounting.cache.headers())
    return response
