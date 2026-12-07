import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from conftest import TEST_KEY
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_balancing_health import Clock
from test_logging import logs
from test_tenants import admin_headers, app_of

from app.core.config import Settings
from app.db.models import RequestAttempt, RequestLog
from app.main import create_app
from app.providers.mock import MockProvider
from app.registry.models import MockScript

BODY = {"model": "pool", "messages": [{"role": "user", "content": "hello"}]}


def configure(settings: Settings, path: Path) -> None:
    model: dict[str, Any] = {
        "name": "pool",
        "input_price_per_1m": 1,
        "output_price_per_1m": 2,
        "tier": "small",
        "context_window": 8192,
        "enabled": True,
        "balancing": "weighted_round_robin",
        "deployments": [
            {"id": "a", "provider": "mock", "upstream_model": "echo", "weight": 3},
            {
                "id": "b",
                "provider": "mock",
                "upstream_model": "echo",
                "weight": 1,
                "input_price_per_million": 10,
            },
        ],
    }
    path.write_text(yaml.safe_dump({"models": [model]}), encoding="utf-8")
    settings.models_path = path
    settings.retry_base_delay_ms = settings.retry_max_delay_ms = 0
    settings.health.consecutive_failures = 1
    settings.health.cooldown_seconds = 2


@pytest.fixture
def pool(settings: Settings, tmp_path: Path) -> Iterator[TestClient]:
    configure(settings, tmp_path / "models.yaml")
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        yield client


def states(client: TestClient) -> dict[str, Any]:
    response = client.get("/admin/deployments", headers=admin_headers(client))
    assert response.status_code == 200
    return {row["id"]: row for row in response.json()}


def test_spread_accounting_admin(pool: TestClient, auth: dict[str, str]) -> None:
    counts = {"a": 0, "b": 0}
    for _ in range(20):
        response = pool.post("/v1/chat/completions", json=BODY, headers=auth)
        assert response.status_code == 200
        counts[response.headers["X-Gateway-Deployment"]] += 1
    assert counts == {"a": 15, "b": 5}
    rows = logs(pool)
    assert len(rows) == 20
    assert {row.deployment_id for row in rows} == {"a", "b"}
    assert {row.input_price_per_million for row in rows} == {1, 10}
    trail = pool.get(f"/admin/requests/{rows[0].id}/attempts", headers=admin_headers(pool)).json()
    assert trail[0]["deployment_id"] == rows[0].deployment_id
    usage = pool.get("/admin/usage?group_by=deployment", headers=admin_headers(pool)).json()["data"]
    assert {row["group"]: row["requests"] for row in usage} == counts
    assert all(row["in_flight"] == 0 for row in states(pool).values())
    assert pool.get("/admin/deployments").status_code == 401
    for action in ["disable", "enable", "reset-circuit"]:
        response = pool.post(f"/admin/deployments/a/{action}", headers=admin_headers(pool))
        assert response.status_code == 200
        assert response.json()["disabled"] == (action == "disable")
    assert pool.post("/admin/deployments/a/invalid", headers=admin_headers(pool)).status_code == 404
    assert (
        pool.post("/admin/deployments/missing/disable", headers=admin_headers(pool)).status_code
        == 404
    )
    assert "secret" not in str(states(pool)).lower()


def test_failover_recovery_and_last_resort(pool: TestClient, auth: dict[str, str]) -> None:
    gateway = app_of(pool).state.gateway
    clock = Clock()
    gateway.health.clock = clock
    gateway.providers["deployment:a"] = MockProvider(script=MockScript(failure_probability=1))
    response = pool.post("/v1/chat/completions", json=BODY, headers=auth)
    assert response.status_code == 200
    assert response.headers["X-Gateway-Deployment"] == "b"
    assert response.headers["X-Gateway-Attempts"] == "2"
    assert response.headers["X-Gateway-Fallback-Used"] == "false"
    assert states(pool)["a"]["circuit_state"] == "OPEN"
    gateway.providers["deployment:a"] = MockProvider()
    clock.now = 2
    # Smooth round robin guarantees that a is tried during this short sequence.
    for _ in range(5):
        assert pool.post("/v1/chat/completions", json=BODY, headers=auth).status_code == 200
    assert states(pool)["a"]["circuit_state"] == "CLOSED"
    gateway.providers["deployment:a"] = MockProvider(script=MockScript(failure_probability=1))
    gateway.providers["deployment:b"] = MockProvider(script=MockScript(failure_probability=1))
    response = pool.post("/v1/chat/completions", json=BODY, headers=auth)
    assert response.status_code == 503
    assert int(response.headers["Retry-After"]) >= 1
    assert (
        sum(row["transition_counters"].get("last_resort", 0) for row in states(pool).values()) == 1
    )
    response = pool.post("/v1/chat/completions", json=BODY, headers=auth)
    assert response.status_code == 503
    assert response.headers["X-Gateway-Attempts"] == "1"
    assert all(row["in_flight"] == 0 for row in states(pool).values())


@pytest.mark.parametrize(
    "failure", ["bad_request", "retry_after_20", "auth_error", "malformed_stream"]
)
def test_error_health(pool: TestClient, auth: dict[str, str], failure: str) -> None:
    response = pool.post(
        "/v1/chat/completions",
        json={**BODY, "stream": failure == "malformed_stream"},
        headers={**auth, "X-Mock-Failure": failure},
    )
    h = states(pool)["a"]
    assert h["in_flight"] == 0
    if failure == "bad_request":
        assert response.status_code == 400
        assert h["circuit_state"] == "CLOSED"
        assert h["recent_failures"] == 0
    else:
        assert h["circuit_state"] == "OPEN"
        if failure != "malformed_stream":
            assert h["consecutive_failures"] == 0
        else:
            assert response.status_code == 200
            assert '"error"' in response.text


async def test_concurrency_failures_cancellations_stream_cleanup(
    settings: Settings, tmp_path: Path
) -> None:
    configure(settings, tmp_path / "models.yaml")
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        gateway = app.state.gateway
        gateway.providers["deployment:a"] = MockProvider(
            script=MockScript(failure_probability=0.3, seed=1)
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            async def run(i: int) -> None:
                response = await client.post(
                    "/v1/chat/completions",
                    json={**BODY, "stream": i % 3 == 0},
                    headers={"Authorization": "Bearer " + TEST_KEY},
                )
                assert response.status_code == 200

            await asyncio.gather(*(run(i) for i in range(200)))
        # Explicit consumer cancellation covers streams before and after first content.
        from app.schemas.chat import ChatRequest
        from app.services.executor import ExecutionReport

        chat = ChatRequest.model_validate({**BODY, "stream": True})
        for after_first in [False, True]:
            gateway.providers["deployment:a"] = MockProvider(10000)
            await gateway.health.override("a", "reset-circuit")
            candidates = [gateway.models.models[0].target(gateway.models.models[0].routes()[0])]
            report = ExecutionReport()
            stream = gateway.executor.execute(chat, candidates, report)
            if after_first:
                gateway.providers["deployment:a"] = MockProvider()
                await anext(stream)
                await stream.aclose()
            else:
                task = asyncio.create_task(anext(stream))
                for _ in range(10):
                    await asyncio.sleep(0)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                await stream.aclose()
        await app.state.usage_logger.flush()
        async with app.state.database.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(RequestLog)) == 200
            assert (
                await session.scalar(select(func.count()).select_from(RequestAttempt)) or 0
            ) >= 200
        assert app.state.usage_logger.failed_records == app.state.usage_logger.dropped_records == 0
        for deployment_id in ["a", "b"]:
            h = await gateway.health.snapshot(deployment_id)
            assert h["in_flight"] == h["probes"] == 0
            assert h["circuit_state"] in ("CLOSED", "OPEN", "HALF_OPEN")


def test_cross_model_fallback_after_both_deployments_fail(
    settings: Settings, tmp_path: Path, auth: dict[str, str]
) -> None:
    from test_tenants import create_key, create_tenant

    configure(settings, tmp_path / "models.yaml")
    config = yaml.safe_load(settings.models_path.read_text(encoding="utf-8"))
    config["models"][0]["fallbacks"] = ["backup"]
    config["models"].append(
        {
            "name": "backup",
            "provider": "mock",
            "upstream_model": "backup",
            "input_price_per_1m": 0,
            "output_price_per_1m": 0,
            "tier": "small",
            "context_window": 8192,
            "enabled": True,
        }
    )
    settings.models_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    with TestClient(create_app(settings)) as client:
        gateway = app_of(client).state.gateway
        for deployment in ["a", "b"]:
            gateway.providers["deployment:" + deployment] = MockProvider(
                script=MockScript(failure_probability=1)
            )
        response = client.post("/v1/chat/completions", json=BODY, headers=auth)
        assert response.status_code == 200
        assert response.headers["X-Gateway-Deployment"] == "backup"
        assert response.headers["X-Gateway-Fallback-Used"] == "true"
        assert response.headers["X-Gateway-Attempts"] == "3"
        tenant = create_tenant(client, allowed_models=["pool"])
        key = create_key(client, tenant["id"])
        denied = client.post(
            "/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer " + key["key"]}
        )
        assert denied.status_code == 503
        rows = logs(client)
        assert rows[0].deployment_id == "backup" and rows[0].attempts == 3
        assert rows[1].resolved_model == "pool"
