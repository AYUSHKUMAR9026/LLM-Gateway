import logging
import random
import re
import time
import uuid
from datetime import UTC, datetime

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_body, error_response
from app.observability.correlation import CONTEXT


class RequestIDMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        candidates = Headers(scope=scope).getlist("x-request-id")
        candidate = candidates[0] if len(candidates) == 1 else ""
        request_id = (
            candidate if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", candidate) else uuid.uuid4().hex
        )
        scope.setdefault("state", {})["request_id"] = request_id
        # This ID is a database identity and a Redis accounting identity.
        gateway_id = uuid.uuid4()
        context_token = CONTEXT.set(
            {"request_id": request_id, "gateway_request_id": str(gateway_id)}
        )
        scope["state"]["gateway_request_id"] = gateway_id
        scope["state"]["gateway_started_at"] = time.perf_counter()
        scope["state"]["gateway_created_at"] = datetime.now(UTC)
        started = time.monotonic()
        status = 500
        response_started = False

        async def send_with_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
                MutableHeaders(scope=message)["X-Gateway-Request-ID"] = str(gateway_id)
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            logging.getLogger("gateway").error(
                "unexpected_error",
                extra={"request_id": request_id, "exception_type": type(exc).__name__},
            )
            if not response_started:
                response = error_response(
                    Request(scope),
                    500,
                    error_body("An internal server error occurred.", "internal_error"),
                )
                await response(scope, receive, send_with_id)
        finally:
            rate = scope["app"].state.settings.access_log_sample_rate
            if status >= 400 or random.random() < rate:
                logging.getLogger("gateway").info(
                    "request_complete",
                    extra={
                        "request_id": request_id,
                        "method": scope["method"],
                        "status": status,
                        "duration_ms": round((time.monotonic() - started) * 1000, 2),
                    },
                )
            CONTEXT.reset(context_token)
