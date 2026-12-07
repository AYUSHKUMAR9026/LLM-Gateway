import asyncio
from collections.abc import AsyncGenerator
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_api import BODY
from test_tenants import app_of

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.models import RequestLog
from app.db.session import Database
from app.providers.base import ProviderRequest
from app.providers.mock import MockProvider
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest, NormalizedChunk
from app.services.accounting import RequestAccounting
from app.services.cost import estimate_usage
from app.services.usage_logger import UsageLogger


def logs(client: TestClient) -> list[RequestLog]:
    state = app_of(client).state

    async def collect() -> list[RequestLog]:
        await state.usage_logger.flush()
        async with state.database.sessions() as session:
            return list(await session.scalars(select(RequestLog).order_by(RequestLog.created_at)))

    assert client.portal is not None
    return client.portal.call(collect)


def test_cost_snapshot_and_single_log(client: TestClient, auth: dict[str, str]) -> None:
    models = app_of(client).state.gateway.models
    models.models[0] = models.models[0].model_copy(
        update={"input_price_per_1m": Decimal("1.5"), "output_price_per_1m": Decimal("2.5")}
    )
    response = client.post("/v1/chat/completions", json=BODY, headers=auth)
    models.models[0] = models.models[0].model_copy(update={"input_price_per_1m": Decimal("99")})
    rows = logs(client)
    assert len(rows) == 1
    row = rows[0]
    assert str(row.id) == response.headers["X-Gateway-Request-ID"]
    assert row.status == "success" and row.http_status == 200
    assert row.cost == Decimal("0.00000900")
    assert row.input_price_per_million == Decimal("1.5")
    assert row.resolved_model == "mock-echo" and row.provider == "mock"
    assert row.upstream_model == "echo" and not row.usage_estimated
    assert row.time_to_first_token_ms is None and row.latency_ms >= 0
    assert row.request_body is None and row.response_body is None


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "failure,status,code",
    [
        ("timeout", 503, "provider_unavailable"),
        ("rate_limit", 503, "provider_unavailable"),
        ("unavailable", 503, "provider_unavailable"),
        ("bad_request", 400, "provider_bad_request"),
        ("auth_error", 503, "provider_unavailable"),
        ("malformed_stream", 502, "provider_error"),
    ],
)
def test_error_logs(
    client: TestClient, auth: dict[str, str], stream: bool, failure: str, status: int, code: str
) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "stream": stream},
        headers={**auth, "X-Mock-Failure": failure},
    )
    expected = 200 if stream and failure == "malformed_stream" else status
    assert response.status_code == expected
    rows = logs(client)
    assert len(rows) == 1
    assert rows[0].status == "error" and rows[0].error_type == code
    assert rows[0].http_status == expected and rows[0].cost == 0


class NoUsageMock(MockProvider):
    async def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        async for chunk in super().stream(request):
            if chunk.usage is None:
                yield chunk


@pytest.mark.parametrize("estimated", [False, True])
@pytest.mark.parametrize("bodies", [False, True])
def test_stream_usage_and_privacy(
    client: TestClient, auth: dict[str, str], estimated: bool, bodies: bool
) -> None:
    state = app_of(client).state
    state.settings.log_request_bodies = bodies
    if estimated:
        state.gateway.providers["mock"] = NoUsageMock()
    response = client.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=auth)
    assert response.text.endswith("data: [DONE]\n\n")
    (row,) = logs(client)
    assert row.usage_estimated == estimated
    assert row.time_to_first_token_ms is not None
    assert row.status == "success" and row.time_to_first_token_ms <= row.latency_ms
    if estimated:
        expected = estimate_usage(ChatRequest.model_validate(BODY), "Mock response: Hello")
        assert row.total_tokens == expected.total_tokens
    if bodies:
        assert row.request_body == {**ChatRequest.model_validate(BODY).model_dump(), "stream": True}
        assert row.response_body and row.response_body["chunks"]
    else:
        assert row.request_body is None and row.response_body is None


def test_body_logging_opt_in_and_unauthenticated_excluded(
    client: TestClient, auth: dict[str, str]
) -> None:
    app_of(client).state.settings.log_request_bodies = True
    assert client.post("/v1/chat/completions", json=BODY).status_code == 401
    assert logs(client) == []
    client.post("/v1/chat/completions", json=BODY, headers=auth)
    (row,) = logs(client)
    assert row.request_body is not None and row.response_body is not None
    assert "Authorization" not in str(row.request_body)


def test_resolution_failures_and_unexpected(client: TestClient, auth: dict[str, str]) -> None:
    for model in ("missing", "openai/gpt-4o-mini"):
        client.post("/v1/chat/completions", json={**BODY, "model": model}, headers=auth)
    rows = logs(client)
    assert len(rows) == 2 and all(row.status == "error" for row in rows)
    assert rows[0].resolved_model is None and rows[0].cost == 0
    assert rows[1].resolved_model == "gpt-4o-mini" and rows[1].provider == "openai"


async def test_queue_full_disabled_and_throttled_touches(settings: Settings) -> None:
    settings.usage_queue_size = 1
    settings.auth_cache_max_entries = 1
    database = Database(settings)
    writer = UsageLogger(database.sessions, settings)
    writer.submit({})
    writer.submit({})
    assert writer.dropped_records == 1
    key = uuid4()
    writer.touch(key)
    assert writer.dropped_touches == 1
    writer.queue.get_nowait()
    writer.queue.task_done()
    writer.touch(key)
    writer.touch(key)
    assert writer.queue.qsize() == 1
    writer.queue.get_nowait()
    writer.queue.task_done()
    writer.touch(uuid4())
    assert len(writer._last_touch) == 1
    writer.queue.get_nowait()
    writer.queue.task_done()
    settings.usage_logging_enabled = False
    writer.submit({})
    assert writer.queue.empty()
    await writer.close()
    await database.close()


class FailingWriter(UsageLogger):
    async def _write(self, batch: list[Any]) -> None:
        raise RuntimeError("database unavailable")


class BlockingWriter(UsageLogger):
    async def _write(self, batch: list[Any]) -> None:
        await asyncio.Event().wait()


async def test_writer_failure_and_shutdown_timeout(settings: Settings) -> None:
    settings.usage_batch_size = 1
    settings.usage_shutdown_timeout = 0.03
    database = Database(settings)
    writer = FailingWriter(database.sessions, settings)
    writer.start()
    writer.submit({})
    await writer.flush()
    assert writer.failed_records == 1
    await writer.close()
    blocked = BlockingWriter(database.sessions, settings)
    blocked.start()
    blocked.submit({})
    blocked.submit({})
    await blocked.close()
    assert blocked.dropped_records == 2
    assert blocked._task is not None and blocked._task.done()
    await database.close()


async def test_accounting_never_breaks_requests(settings: Settings) -> None:
    database = Database(settings)
    writer = UsageLogger(database.sessions, settings)
    context = AuthContext(uuid4(), "test", uuid4(), None)
    record = RequestAccounting(writer, context, uuid4(), ChatRequest.model_validate(BODY))
    with patch.object(writer, "submit", side_effect=RuntimeError("failed")):
        record.finish()
        record.finish()
    assert writer.failed_records == 1
    for error in (RuntimeError(), GatewayError(403, "forbidden", "model_not_allowed")):
        record = RequestAccounting(writer, context, uuid4(), ChatRequest.model_validate(BODY))
        record.model = ModelRegistry.load(settings.models_path).models[0]
        record.finish(error)
        value = writer.queue.get_nowait()
        assert isinstance(value, dict) and value["status"] == "error"
        writer.queue.task_done()
    await database.close()


async def test_immediate_flush_deadline(settings: Settings) -> None:
    settings.usage_flush_interval = 1e-12
    database = Database(settings)
    writer = UsageLogger(database.sessions, settings)
    with patch.object(writer, "_write", new=AsyncMock()) as write:
        writer.start()
        writer.submit({})
        await writer.flush()
        write.assert_awaited_once()
        await writer.close()
    await database.close()
