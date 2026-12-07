import asyncio
import time

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_body, error_response
from app.providers.errors import RequestDeadlineExceeded


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        maximum = scope["app"].state.settings.max_body_bytes
        declared = Headers(scope=scope).get("content-length")
        if declared is not None and (not declared.isdecimal() or int(declared) > maximum):
            await error_response(
                Request(scope),
                413,
                error_body(
                    "Request body is too large.", "request_too_large", "invalid_request_error"
                ),
            )(scope, receive, send)
            return
        # Buffer only up to the configured limit, including requests without Content-Length.
        messages: list[Message] = []
        total = 0
        while True:
            if scope.get("path") == "/v1/chat/completions":
                remaining = scope["app"].state.settings.request_deadline_seconds - (
                    time.perf_counter() - scope["state"]["gateway_started_at"]
                )
                try:
                    message = await asyncio.wait_for(receive(), max(0, remaining))
                except TimeoutError:
                    error = RequestDeadlineExceeded()
                    await error_response(
                        Request(scope), 504, error_body(error.message, error.code)
                    )(scope, receive, send)
                    return
            else:
                message = await receive()
            if message["type"] == "http.disconnect":
                return
            total += len(message.get("body", b""))
            if total > maximum:
                await error_response(
                    Request(scope),
                    413,
                    error_body(
                        "Request body is too large.", "request_too_large", "invalid_request_error"
                    ),
                )(scope, receive, send)
                return
            messages.append(message)
            if not message.get("more_body", False):
                break
        iterator = iter(messages)

        async def replay() -> Message:
            message = next(iterator, None)
            return message if message is not None else await receive()

        await self.app(scope, replay, send)
