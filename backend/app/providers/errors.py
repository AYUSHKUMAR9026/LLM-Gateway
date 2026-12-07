class ProviderError(Exception):
    status_code = 502
    code = "provider_error"
    is_retryable = False
    message = "The upstream provider returned an invalid response."

    def __init__(self, upstream_status_code: int | None = None) -> None:
        self.upstream_status_code = upstream_status_code
        super().__init__(self.message)


class ProviderTimeout(ProviderError):
    status_code = 504
    code = "provider_timeout"
    is_retryable = True
    message = "The upstream provider timed out."


class ProviderRateLimited(ProviderError):
    status_code = 429
    code = "provider_rate_limited"
    is_retryable = True
    message = "The upstream provider rate limit was reached."


class ProviderUnavailable(ProviderError):
    status_code = 503
    code = "provider_unavailable"
    is_retryable = True
    message = "The upstream provider is unavailable."


class ProviderBadRequest(ProviderError):
    status_code = 400
    code = "provider_bad_request"
    message = "The upstream provider rejected the request."


class ProviderAuthError(ProviderError):
    status_code = 502
    code = "provider_auth_error"
    message = "The upstream provider authentication failed."


def from_status(status: int) -> ProviderError:
    if status in (408, 504):
        return ProviderTimeout(status)
    if status == 429:
        return ProviderRateLimited(status)
    if status in (401, 403):
        return ProviderAuthError(status)
    if status >= 500:
        return ProviderUnavailable(status)
    return ProviderBadRequest(status)
