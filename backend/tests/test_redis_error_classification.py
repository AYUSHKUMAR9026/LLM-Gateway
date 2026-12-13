from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ConnectionError, RedisError, ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.core.config import Settings
from app.core.errors import GatewayError
from app.services.redis_runtime import RedisRuntime


@pytest.mark.parametrize("fail_open", [True, False])
@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (TimeoutError(), "timeout"),
        (RedisTimeoutError(), "timeout"),
        (ConnectionError(), "connection"),
        (OSError(), "connection"),
        (ResponseError(), "script"),
        (RedisError(), "other"),
    ],
)
async def test_error_classification(error: Exception, kind: str, fail_open: bool) -> None:
    runtime = RedisRuntime(Settings(redis_fail_open=fail_open, redis_error_threshold=1))
    try:
        operation = AsyncMock(side_effect=error)
        if fail_open:
            assert await runtime.call(operation) is None
            assert await runtime.call(operation) is None
            assert runtime.counters["guard_skipped"] == 1
        else:
            with pytest.raises(GatewayError):
                await runtime.call(operation)
        assert runtime.counters["errors:" + kind] == 1
        assert runtime.counters["fail_open" if fail_open else "fail_closed"] == 1
        assert runtime.counters["errors"] == 1
    finally:
        await runtime.close()
