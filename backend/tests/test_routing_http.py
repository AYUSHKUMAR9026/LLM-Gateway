from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from test_tenants import admin_headers, app_of

from app.db.models import RequestLog


def tenant_id(client: TestClient) -> str:
    return str(client.get("/admin/tenants", headers=admin_headers(client)).json()["data"][0]["id"])


def set_routing(client: TestClient, **settings: str) -> None:
    response = client.patch(
        f"/admin/tenants/{tenant_id(client)}/routing", headers=admin_headers(client), json=settings
    )
    assert response.status_code == 200, response.text


def send(client: TestClient, auth: dict[str, str], model: str = "auto", **extra: Any) -> Any:
    return client.post(
        "/v1/chat/completions",
        headers=auth,
        json={
            "model": model,
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0,
            **extra,
        },
    )


def logs(client: TestClient) -> list[RequestLog]:
    state = app_of(client).state

    async def read() -> list[RequestLog]:
        await state.usage_logger.flush()
        async with state.database.sessions() as session:
            return list(await session.scalars(select(RequestLog)))

    assert client.portal
    return client.portal.call(read)


def test_live_explicit_modes_and_metadata(client: TestClient, auth: dict[str, str]) -> None:
    # Force heterogeneous off/on/error/stream records into one executemany batch.
    app_of(client).state.settings.usage_flush_interval = 0.5
    assert send(client, auth).status_code == 404
    assert "auto" not in [m["id"] for m in client.get("/v1/models", headers=auth).json()["data"]]
    # Allow only the mock provider. No real provider can be selected in tests.
    identity = tenant_id(client)
    client.patch(
        f"/admin/tenants/{identity}",
        headers=admin_headers(client),
        json={"allowed_models": ["mock-echo"]},
    )
    set_routing(client, mode="on")
    assert "auto" in [m["id"] for m in client.get("/v1/models", headers=auth).json()["data"]]
    response = send(client, auth)
    assert response.status_code == 200, response.text
    assert response.headers["X-Gateway-Route-Model"] == "mock-echo"
    assert response.json()["model"] == "auto"
    assert send(client, auth, "mock-echo").headers.get("X-Gateway-Route-Model") is None
    stream = send(client, auth, stream=True)
    assert stream.status_code == 200 and "[DONE]" in stream.text
    assert stream.headers["X-Gateway-Route-Tier"] == "small"
    routed = [r for r in logs(client) if r.requested_model == "auto" and r.status == "success"]
    assert routed and all(r.routed_model == "mock-echo" and r.route_mode == "on" for r in routed), [
        (r.http_status, r.routed_model, r.route_mode) for r in routed
    ]
    set_routing(client, mode="shadow")
    assert send(client, auth, "mock-echo").status_code == 200
    shadow = logs(client)[-1]
    assert shadow.shadow_tier == "small" and shadow.resolved_model == "mock-echo"
    assert shadow.request_body is None and shadow.response_body is None
    assert send(client, auth).status_code == 404


def test_admin_simulation_validation_stats(client: TestClient, auth: dict[str, str]) -> None:
    identity = tenant_id(client)
    assert client.get("/admin/routing/config").status_code == 401
    config = client.get("/admin/routing/config", headers=admin_headers(client))
    assert config.status_code == 200 and "thresholds" in config.json()
    for body in ({"mode": "bad"}, {"policy": None}, {"engine": "numpy"}):
        assert (
            client.patch(
                f"/admin/tenants/{identity}/routing", headers=admin_headers(client), json=body
            ).status_code
            == 400
        )
    before = len(logs(client))
    result = client.post(
        "/admin/routing/simulate",
        headers=admin_headers(client),
        json={
            "tenant_id": identity,
            "messages": [{"role": "user", "content": "private content"}],
            "policy": "cost",
        },
    )
    assert result.status_code == 200, result.text
    assert "private content" not in result.text and len(logs(client)) == before
    set_routing(client, mode="shadow")
    assert send(client, auth, "mock-echo").status_code == 200
    logs(client)
    stats = client.get("/admin/routing/stats?tenant_id=" + identity, headers=admin_headers(client))
    assert stats.status_code == 200, stats.text
    assert stats.json()["shadow_samples"] == 1


def test_admin_missing_tenant_and_shadow_filter_failure(
    client: TestClient, auth: dict[str, str]
) -> None:
    from uuid import uuid4

    identity = str(uuid4())
    assert (
        client.patch(
            f"/admin/tenants/{identity}/routing", headers=admin_headers(client), json={"mode": "on"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/admin/routing/simulate",
            headers=admin_headers(client),
            json={"tenant_id": identity, "messages": [{"role": "user", "content": "hi"}]},
        ).status_code
        == 404
    )
    identity = tenant_id(client)
    client.patch(
        f"/admin/tenants/{identity}", headers=admin_headers(client), json={"allowed_models": []}
    )
    assert (
        client.patch(
            f"/admin/tenants/{identity}/routing", headers=admin_headers(client), json={"mode": "on"}
        ).status_code
        == 400
    )
    client.patch(
        f"/admin/tenants/{identity}",
        headers=admin_headers(client),
        json={"allowed_models": ["mock-echo"]},
    )
    set_routing(client, mode="shadow")
    assert (
        send(client, auth, "mock-echo", response_format={"type": "json_object"}).status_code == 200
    )
    assert app_of(client).state.gateway.router.failures == 1
