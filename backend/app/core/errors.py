import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from app.providers.errors import ProviderError


class ErrorDetails(BaseModel):
    message: str
    type: str
    param: None = None
    code: str


class ErrorEnvelope(BaseModel):
    error: ErrorDetails


class GatewayError(Exception):
    def __init__(
        self, status: int, message: str, code: str, error_type: str = "invalid_request_error"
    ) -> None:
        self.status = status
        self.message = message
        self.code = code
        self.error_type = error_type
        self.headers: dict[str, str] = {}
        super().__init__(message)


def error_body(message: str, code: str, error_type: str = "server_error") -> dict[str, Any]:
    return {"error": {"message": message, "type": error_type, "param": None, "code": code}}


def error_response(request: Request, status: int, body: dict[str, Any]) -> JSONResponse:
    headers = {"X-Request-ID": getattr(request.state, "request_id", "unknown")}
    report = getattr(request.state, "execution_report", None)
    if report is not None:
        headers.update(report.headers())
    accounting = getattr(request.state, "accounting", None)
    if accounting is not None:
        if accounting.request.model == "auto" and accounting.route is not None:
            headers.update(accounting.route_headers())
        if accounting.admission is not None:
            headers.update(accounting.admission.headers)
        if accounting.cache is not None:
            headers.update(accounting.cache.headers())
        else:
            headers.update(
                {"X-Gateway-Cache": "skip", "X-Gateway-Cache-Reason": "request_not_executed"}
            )
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(body, status_code=status, headers=headers)


def register_error_handlers(app: FastAPI) -> None:
    def invalidation_rejection(request: Request, code: str) -> None:
        if request.url.path in ("/admin/cache/invalidate", "/v1/cache/invalidate") and not getattr(
            request.state, "cache_invalidation_rejected", False
        ):
            from app.api.cache_invalidation import rejected

            rejected(
                request, code, "admin" if request.url.path.startswith("/admin/") else "tenant_key"
            )

    @app.exception_handler(GatewayError)
    async def gateway_error(request: Request, exc: GatewayError) -> JSONResponse:
        invalidation_rejection(request, exc.code)
        response = error_response(
            request, exc.status, error_body(exc.message, exc.code, exc.error_type)
        )
        response.headers.update(exc.headers)
        return response

    @app.exception_handler(ProviderError)
    async def provider_error(request: Request, exc: ProviderError) -> JSONResponse:
        response = error_response(request, exc.status_code, error_body(exc.message, exc.code))
        if exc.upstream_error_code is not None:
            response.headers["X-Gateway-Upstream-Error-Code"] = exc.upstream_error_code
        if exc.upstream_error_summary is not None:
            response.headers["X-Gateway-Upstream-Error-Summary"] = exc.upstream_error_summary
        if exc.upstream_status_code is not None and exc.retry_after is not None:
            response.headers["X-Gateway-Upstream-Retry-After-Seconds"] = str(exc.retry_after)
        if exc.status_code in (429, 503) and exc.retry_after is not None:
            import math

            maximum = request.app.state.settings.retry_after_max_seconds
            response.headers["Retry-After"] = str(math.ceil(min(exc.retry_after, maximum)))
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        invalidation_rejection(request, "invalid_request")
        return error_response(
            request,
            422
            if (
                request.url.path.endswith(("/rate-limits", "/budget"))
                or request.url.path.startswith("/admin/budget")
            )
            else 400,
            error_body(
                "Invalid request body or parameters.", "invalid_request", "invalid_request_error"
            ),
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return error_response(
            request,
            exc.status_code,
            error_body(
                "The requested resource or method is not available.",
                f"http_{exc.status_code}",
                "invalid_request_error",
            ),
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logging.getLogger("gateway").error(
            "unexpected_error",
            extra={
                "request_id": getattr(request.state, "request_id", "unknown"),
                "exception_type": type(exc).__name__,
            },
        )
        return error_response(
            request, 500, error_body("An internal server error occurred.", "internal_error")
        )
