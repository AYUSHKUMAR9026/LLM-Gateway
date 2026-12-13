"""Pure ASGI middleware includes streaming bodies and post-response settlement."""

from time import perf_counter
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.observability.context import METRICS
from app.observability.metrics import Metrics
from app.observability.runtime import Exposure
from app.observability.timing import CURRENT, Timing

METHODS = ("GET", "POST", "PATCH", "DELETE", "PUT", "OPTIONS", "HEAD", "other")


class MetricsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope["app"].state
        config = state.settings
        metrics: Metrics = state.prometheus
        if scope["path"] == "/metrics" and config.metrics_mode == "route":
            token = config.metrics_token.get_secret_value() if config.metrics_token else ""
            # Missing configuration never enables public route exposition.
            await Exposure(metrics, token or "disabled-unconfigured-token")(scope, receive, send)
            return
        if not metrics.enabled:
            await self.app(scope, receive, send)
            return
        endpoint = scope["path"] if scope["path"] in state.metrics_endpoints else "other"
        method = scope["method"] if scope["method"] in METHODS else "other"
        children = state.http_metrics[endpoint, method]
        inflight = state.http_inflight
        inflight.inc()
        timing = Timing(metrics)
        token_context = CURRENT.set(timing)
        metrics_context = METRICS.set(metrics)
        started, status, received, sent = perf_counter(), 500, 0, 0

        async def measured_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
            return message

        async def measured_send(message: Message) -> None:
            nonlocal status, sent
            if message["type"] == "http.response.start":
                status = message["status"]
                if config.server_timing_enabled:
                    try:
                        timing.mark("settle")
                        MutableHeaders(scope=message)["Server-Timing"] = timing.header()
                    except Exception:
                        metrics.bind("metrics_errors").inc()
            elif message["type"] == "http.response.body":
                sent += len(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, measured_receive, measured_send)
        finally:
            try:
                children[0][min(5, max(1, status // 100)) - 1].inc()
                children[1].observe(perf_counter() - started)
                children[2].observe(received)
                children[3].observe(sent)
                timing.finish()
                state.observer.request(scope.get("state", {}).get("accounting"))
            except Exception:
                metrics.bind("metrics_errors").inc()
            finally:
                inflight.dec()
                CURRENT.reset(token_context)
                METRICS.reset(metrics_context)


def bind_http(metrics: Metrics, endpoints: set[str]) -> dict[tuple[str, str], Any]:
    return {
        (endpoint, method): (
            tuple(
                metrics.bind("http_requests", endpoint, method, code)
                for code in ("1xx", "2xx", "3xx", "4xx", "5xx")
            ),
            metrics.bind("http_duration_seconds", endpoint, method),
            metrics.bind("http_request_bytes", endpoint, method),
            metrics.bind("http_response_bytes", endpoint, method),
        )
        for endpoint in endpoints
        for method in METHODS
    }
