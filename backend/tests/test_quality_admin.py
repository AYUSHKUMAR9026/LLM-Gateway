from dataclasses import fields

from fastapi.testclient import TestClient
from test_routing_http import tenant_id
from test_tenants import admin_headers, app_of

from app.core.auth import AuthContext
from app.quality.settings import QualitySettings


def test_quality_defaults_and_validation(client: TestClient, auth: dict[str, str]) -> None:
    path = f"/admin/tenants/{tenant_id(client)}/quality"
    missing = "/admin/tenants/00000000-0000-0000-0000-000000000000/quality"
    headers = admin_headers(client)
    assert client.get(path).status_code == 401
    assert client.get(path, headers=headers).json() == QualitySettings().model_dump()
    assert client.get(missing, headers=headers).status_code == 404
    assert client.patch(path, json={}).status_code == 401
    assert client.patch(path, headers=headers, json={}).json() == QualitySettings().model_dump()
    assert set(QualitySettings.model_fields) <= {f.name for f in fields(AuthContext)}
    # Populate authentication cache before the update, then verify eviction.
    assert client.get("/v1/models", headers=auth).status_code == 200
    for body in (
        {"cascade_mode": "invalid"},
        {"cascade_max_escalations": -1},
        {"cascade_max_escalations": 3},
        {"on_uncertain": "invalid"},
        {"judge_mode": "invalid"},
        {"judge_mode": "uncertain"},
        {"judge_sample_rate": 2},
        {"judge_sample_rate": -1},
        {"judge_max_per_minute": -1},
        {"judge_max_per_minute": 1001},
        {"judge_timeout": 0},
        {"judge_timeout": 61},
        {"quality_sampling_rate": 2},
        {"quality_sampling_rate": -1},
        {"unknown": True},
        {"cascade_mode": None},
    ):
        assert client.patch(path, headers=headers, json=body).status_code == 400, body
    updated = client.patch(
        path, headers=headers, json={"cascade_mode": "shadow", "on_uncertain": "escalate"}
    )
    assert updated.status_code == 200
    assert client.get(path, headers=headers).json() == updated.json()
    assert not app_of(client).state.authenticator.cache
    assert (
        client.patch(
            path, headers=headers, json={"judge_mode": "sampled", "judge_model": "missing"}
        ).status_code
        == 400
    )
    assert (
        client.patch(
            missing,
            headers=headers,
            json={},
        ).status_code
        == 404
    )


def test_evaluate_is_deterministic_only(client: TestClient) -> None:
    path = "/admin/quality/evaluate"
    body = {"messages": [{"role": "user", "content": "Calculate 2+3"}], "response_text": "6"}
    assert client.post(path, json=body).status_code == 401
    response = client.post(path, headers=admin_headers(client), json=body)
    assert response.status_code == 200
    result = response.json()
    assert result["verdict"] == "reject"
    assert result["evaluator_version"].startswith("deterministic-v1")
    assert "not a correctness guarantee" in result["limitation"]
    assert (
        client.post(path, headers=admin_headers(client), json={**body, "expected": "5"}).status_code
        == 400
    )
