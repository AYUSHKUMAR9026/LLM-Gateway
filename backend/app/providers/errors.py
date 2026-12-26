class ProviderError(Exception):
    status_code = 502
    code = "provider_error"
    is_retryable = False
    message = "The upstream provider returned an invalid response."

    def __init__(
        self, upstream_status_code: int | None = None, retry_after: float | None = None
    ) -> None:
        self.upstream_status_code = upstream_status_code
        self.retry_after = retry_after
        self.upstream_error_code: str | None = None
        self.upstream_error_summary: str | None = None
        super().__init__(self.message)


class ProviderTimeout(ProviderError):
    status_code = 504
    code = "provider_timeout"
    is_retryable = True
    message = "The upstream provider timed out."


class ProviderFirstChunkTimeout(ProviderTimeout):
    code = "provider_first_chunk_timeout"
    message = "The upstream provider did not start streaming before the timeout."


class ProviderRateLimited(ProviderError):
    status_code = 429
    code = "provider_rate_limited"
    is_retryable = True
    message = "The upstream provider rate or quota limit was reached."


class ProviderQuotaExceeded(ProviderRateLimited):
    code = "provider_quota_exceeded"
    is_retryable = False
    message = "The upstream provider quota is exhausted. Check your provider account and billing."


class ProviderBillingError(ProviderQuotaExceeded):
    status_code = 402
    code = "provider_billing_error"
    message = (
        "The upstream provider requires billing or prepaid credits. Check your provider account."
    )


class ProviderUnavailable(ProviderError):
    status_code = 503
    code = "provider_unavailable"
    is_retryable = True
    message = "The upstream provider is unavailable."


class ProviderConnectionError(ProviderUnavailable):
    code = "provider_connection_error"
    message = "The gateway could not communicate with the upstream provider."


class ProviderCircuitOpen(ProviderUnavailable):
    code = "provider_circuit_open"
    message = "Eligible provider connections are temporarily cooling down after recent failures."


class ProviderModelUnavailable(ProviderError):
    code = "provider_model_unavailable"
    message = "The upstream model is unavailable or restricted for this provider account."


class ProviderBadRequest(ProviderError):
    status_code = 400
    code = "provider_bad_request"
    message = "The upstream provider rejected the request."


class ProviderContextWindowExceeded(ProviderBadRequest):
    code = "context_window_exceeded"
    message = "The request exceeds the model context window."


class ProviderAuthError(ProviderError):
    status_code = 502
    code = "provider_auth_error"
    message = (
        "The upstream provider denied authentication or account access. "
        "Check the provider key and permissions."
    )


def from_status(status: int) -> ProviderError:
    if status in (408, 504):
        return ProviderTimeout(status)
    if status == 429:
        return ProviderRateLimited(status)
    if status == 402:
        return ProviderBillingError(status)
    if status in (401, 403):
        return ProviderAuthError(status)
    if status == 404:
        return ProviderModelUnavailable(status)
    if status >= 500 or status == 498:
        return ProviderUnavailable(status)
    return ProviderBadRequest(status)


class RequestDeadlineExceeded(ProviderTimeout):
    code = "request_deadline_exceeded"
    message = "The gateway request deadline was exhausted."


def parse_retry_after(value: str | None, now: float) -> float | None:
    import math
    from email.utils import parsedate_to_datetime

    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - now
        except (ValueError, TypeError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None
