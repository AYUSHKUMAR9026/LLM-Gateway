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
        maximum_digits = len(str(maximum))
        if declared is not None and (
            not declared.isascii()
            or not declared.isdecimal()
            or len(declared.lstrip("0")) > maximum_digits
            or int(declared.lstrip("0") or "0") > maximum
        ):
            await error_response(
                Request(scope),
                413,
                error_body(
                    "Request body is too large.", "request_too_large", "invalid_request_error"
                ),
            )(scope, receive, send)
            return
        # Buffer only up to the configured limit, including requests without Content-Length.
        body = bytearray()
        started_at = scope.get("state", {}).get("gateway_started_at")
        if started_at is None:
            started_at = time.perf_counter()
        deadline = started_at + scope["app"].state.settings.request_deadline_seconds
        while True:
            try:
                message = await asyncio.wait_for(receive(), max(0, deadline - time.perf_counter()))
            except TimeoutError:
                error = RequestDeadlineExceeded()
                await error_response(Request(scope), 504, error_body(error.message, error.code))(
                    scope, receive, send
                )
                return
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > maximum:
                await error_response(
                    Request(scope),
                    413,
                    error_body(
                        "Request body is too large.", "request_too_large", "invalid_request_error"
                    ),
                )(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        buffered: Message | None = {"type": "http.request", "body": bytes(body)}
        del body

        async def replay() -> Message:
            nonlocal buffered
            message, buffered = buffered, None
            return message if message is not None else await receive()

        await self.app(scope, replay, send)
