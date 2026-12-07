import asyncio
import json
import time
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest
from conftest import TEST_KEY
from fastapi.testclient import TestClient
from openai import OpenAI
from sqlalchemy import select
from starlette.types import Message, Scope
from test_api import BODY
from test_executor import FakeTime
from test_logging import logs
from test_tenants import admin_headers, app_of, create_key, create_tenant

from app.core.config import Settings
from app.db.models import RequestAttempt, RequestLog
from app.main import create_app
from app.providers.base import ProviderRequest
from app.providers.mock import MockProvider
from app.schemas.chat import NormalizedResponse


def deterministic(client: TestClient) -> FakeTime:
    fake = FakeTime()
    executor = app_of(client).state.gateway.executor
    executor.clock, executor.sleep, executor.uniform = fake.clock, fake.sleep, lambda a, b: b / 2
    return fake


def trail(client: TestClient, request_id: str) -> list[dict[str, Any]]:
    result = client.get(f"/admin/requests/{request_id}/attempts", headers=admin_headers(client))
    assert result.status_code == 200
    rows: list[dict[str, Any]] = result.json()
    return rows


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "failure,attempts,fallback",
    [
        ("rate_limit_then_success_2", 2, True),
        ("unavailable", 4, True),
        ("auth_error", 2, True),
        ("bad_request", 1, False),
    ],
)
def test_http_execution(
    client: TestClient,
    auth: dict[str, str],
    stream: bool,
    failure: str,
    attempts: int,
    fallback: bool,
) -> None:
    fake = deterministic(client)
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "mock-primary", "stream": stream},
        headers={**auth, "X-Mock-Failure": failure},
    )
    assert response.status_code == (400 if failure == "bad_request" else 200)
    assert response.headers["X-Gateway-Attempts"] == str(attempts)
    assert response.headers["X-Gateway-Fallback-Used"] == str(fallback).lower()
    assert response.headers["X-Gateway-Provider"] == "mock"
    assert response.headers["X-Gateway-Model"] == ("echo" if fallback else "echo:unavailable")
    assert UUID(response.headers["X-Gateway-Request-ID"])
    if stream and failure != "bad_request":
        assert response.text.endswith("data: [DONE]\n\n")
    (row,) = logs(client)
    assert row.attempts == attempts and row.fallback_used == fallback
    assert row.requested_model == "mock-primary"
    assert row.resolved_model == ("mock-echo" if fallback else "mock-primary")
    rows = trail(client, str(row.id))
    assert len(rows) == attempts
    assert [a["attempt_number"] for a in rows] == list(range(1, attempts + 1))
    assert [a["status"] for a in rows] == ["error"] * (attempts - 1) + [
        "error" if failure == "bad_request" else "success"
    ]
    assert fake.sleeps == (
        [] if failure in ("auth_error", "bad_request", "rate_limit_then_success_2") else [0.05, 0.1]
    )
    usage = client.get("/admin/usage?group_by=provider", headers=admin_headers(client)).json()[
        "data"
    ][0]
    assert Decimal(usage["avg_attempts"]) == attempts
    assert Decimal(usage["fallback_rate"]) == int(fallback)
    assert client.get(f"/admin/requests/{row.id}/attempts").status_code == 401


def test_sdk_fallback(client: TestClient) -> None:
    deterministic(client)
    sdk = OpenAI(
        base_url="http://testserver/v1", api_key=TEST_KEY, http_client=client, max_retries=0
    )
    raw = sdk.chat.completions.with_raw_response.create(
        model="mock-primary", messages=[{"role": "user", "content": "Hi"}]
    )
    assert raw.parse().model == "mock-primary"
    assert raw.headers["X-Gateway-Fallback-Used"] == "true"
    assert raw.headers["X-Gateway-Attempts"] == "4"
    assert raw.headers["X-Gateway-Model"] == "echo"


@pytest.mark.parametrize(
    "failure,status", [("unavailable", 503), ("timeout", 503), ("retry_after_2", 503)]
)
def test_all_fail_and_retry_after(
    client: TestClient, auth: dict[str, str], failure: str, status: int
) -> None:
    deterministic(client)
    response = client.post(
        "/v1/chat/completions", json=BODY, headers={**auth, "X-Mock-Failure": failure}
    )
    assert response.status_code == status
    expected_attempts = 2 if failure == "retry_after_2" else 4
    assert response.headers["X-Gateway-Attempts"] == str(expected_attempts)
    assert int(response.headers["Retry-After"]) >= 1
    assert "error" in response.json()
    (row,) = logs(client)
    assert row.cost == 0 and row.total_tokens == 0
    assert len(trail(client, str(row.id))) == expected_attempts


def test_success_only_cost_snapshot(client: TestClient, auth: dict[str, str]) -> None:
    deterministic(client)
    models = app_of(client).state.gateway.models.models
    models[0] = models[0].model_copy(
        update={"input_price_per_1m": Decimal("1.5"), "output_price_per_1m": Decimal("2.5")}
    )
    models[-1] = models[-1].model_copy(update={"input_price_per_1m": Decimal("999")})
    response = client.post(
        "/v1/chat/completions", json={**BODY, "model": "mock-primary"}, headers=auth
    )
    assert response.status_code == 200
    (row,) = logs(client)
    assert row.cost == Decimal("0.00000900") and row.total_tokens == 4
    assert row.input_price_per_million == Decimal("1.5")
    assert [a["status"] for a in trail(client, str(row.id))] == ["error"] * 3 + ["success"]


@pytest.mark.parametrize("failure,first", [("slow_first_1000", True), ("stall_1_1000", False)])
def test_stream_timeout_http(
    client: TestClient, auth: dict[str, str], failure: str, first: bool
) -> None:
    fake = deterministic(client)
    ex = app_of(client).state.gateway.executor
    fake.timeout_calls = {1} if first else {2}
    ex.wait = fake.wait
    ex.settings.retry_max_attempts_per_target = 1
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "mock-primary", "stream": True},
        headers={**auth, "X-Mock-Failure": failure},
    )
    assert response.status_code == 200
    if first:
        assert response.headers["X-Gateway-Fallback-Used"] == "true"
        assert "provider_timeout" not in response.text
        assert response.headers["X-Gateway-Attempts"] == "2"
    else:
        assert response.headers["X-Gateway-Attempts"] == "1"
        assert "provider_timeout" in response.text
    assert response.text.endswith("data: [DONE]\n\n")
    (row,) = logs(client)
    assert row.status == ("success" if first else "error")
    assert row.http_status == 200
    if not first:
        assert row.cost == 0 and row.total_tokens == 0
    assert len(trail(client, str(row.id))) == (2 if first else 1)


class HangingMock(MockProvider):
    async def complete(self, request: ProviderRequest) -> NormalizedResponse:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


@pytest.mark.parametrize("stream", [False, True])
def test_deadline_measured(client: TestClient, auth: dict[str, str], stream: bool) -> None:
    state = app_of(client).state
    assert client.get("/v1/models", headers=auth).status_code == 200
    assert client.portal is not None
    client.portal.call(state.usage_logger.flush)
    state.settings.request_deadline_seconds = 0.05
    if not stream:
        state.gateway.providers["mock"] = HangingMock()
    started = time.perf_counter()
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "mock-primary", "stream": stream},
        headers={**auth, "X-Mock-Failure": "slow_first_1000"},
    )
    elapsed = time.perf_counter() - started
    assert response.status_code == 504, response.text
    assert response.json()["error"]["code"] == "request_deadline_exceeded"
    assert elapsed < 0.25
    print(
        f"deadline={state.settings.request_deadline_seconds}s "
        f"stream={stream} measured={elapsed:.6f}s"
    )
    (row,) = logs(client)
    assert row.http_status == 504 and row.attempts == 1


def test_fallback_allowlist_http(client: TestClient) -> None:
    deterministic(client)
    tenant = create_tenant(client, allowed_models=["mock-primary"])
    key = create_key(client, tenant["id"])
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "mock-primary"},
        headers={"Authorization": "Bearer " + key["key"]},
    )
    assert response.status_code == 503
    assert response.headers["X-Gateway-Attempts"] == "4"


async def test_mixed_concurrency(settings: Settings, auth: dict[str, str]) -> None:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        ex = app.state.gateway.executor
        ex.settings.retry_base_delay_ms = ex.settings.retry_max_delay_ms = 0
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            semaphore = asyncio.Semaphore(20)

            async def call(index: int) -> httpx.Response:
                async with semaphore:
                    return await client.post(
                        "/v1/chat/completions",
                        headers=auth,
                        json={**BODY, "model": "mock-primary" if index % 2 else "mock-echo"},
                    )

            responses = await asyncio.gather(*(call(i) for i in range(200)))
        assert all(r.status_code == 200 for r in responses)
        await app.state.usage_logger.flush()
        async with app.state.database.sessions() as session:
            rows = list(await session.scalars(select(RequestLog)))
            attempts = list(await session.scalars(select(RequestAttempt)))
        assert len(rows) == 200 and 200 <= len(attempts) <= 500
        assert sum(r.attempts for r in rows) == len(attempts)
        assert sum(r.fallback_used for r in rows) == 100
        assert app.state.usage_logger.dropped_records == app.state.usage_logger.failed_records == 0


@pytest.mark.parametrize("stream", [False, True])
async def test_disconnect_during_backoff(settings: Settings, stream: bool) -> None:
    app = create_app(settings)
    incoming: asyncio.Queue[Message] = asyncio.Queue()
    await incoming.put(
        {
            "type": "http.request",
            "body": json.dumps({**BODY, "model": "mock-primary", "stream": stream}).encode(),
            "more_body": False,
        }
    )
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "server": ("test", 80),
        "client": ("test", 1),
        "headers": [
            (b"authorization", ("Bearer " + TEST_KEY).encode()),
            (b"content-type", b"application/json"),
        ],
    }
    sleeping, cancelled = asyncio.Event(), asyncio.Event()

    async def sleep(seconds: float) -> None:
        sleeping.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def send(message: Message) -> None:
        pass

    async with app.router.lifespan_context(app):
        app.state.gateway.executor.sleep = sleep
        task = asyncio.create_task(app(scope, incoming.get, send))
        try:
            await asyncio.wait_for(sleeping.wait(), 2)
            await incoming.put({"type": "http.disconnect"})
            await asyncio.wait_for(task, 2)
            assert cancelled.is_set()
            await app.state.usage_logger.flush()
            async with app.state.database.sessions() as session:
                row = (await session.scalars(select(RequestLog))).one()
                attempts = list(await session.scalars(select(RequestAttempt)))
            assert row.error_type == "client_disconnected" and row.attempts == 1
            assert len(attempts) == 1 and attempts[0].error_type == "provider_unavailable"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
