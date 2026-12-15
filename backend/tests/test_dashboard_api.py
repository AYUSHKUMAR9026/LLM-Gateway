import base64
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_admin_auth import headers, login, run, seed
from test_tenants import admin_headers, app_of

from app.core.errors import GatewayError
from app.db.models import APIKey, JudgeCall, RequestAttempt, RequestCascadeStep, RequestLog
from app.schemas.dashboard import AnalyticsFilters
from app.services.dashboard import decode_cursor, encode_cursor, metrics, percentile
from app.services.rollups import COUNTERS, LATENCY_BUCKETS_MS, RollupJob

START = datetime(2026, 12, 1, tzinfo=UTC)
RANGE = {"from": START.isoformat(), "to": (START + timedelta(days=1)).isoformat()}


def populate(client: TestClient, count: int = 5) -> list[str]:
    async def insert() -> list[str]:
        app = app_of(client)
        identities = []
        async with app.state.database.sessions.begin() as db:
            key = (await db.scalars(select(APIKey))).one()
            for i in range(count):
                identity = uuid4()
                identities.append(str(identity))
                db.add(
                    RequestLog(
                        id=identity,
                        tenant_id=key.tenant_id,
                        api_key_id=key.id,
                        created_at=START + timedelta(hours=2),
                        requested_model="auto",
                        resolved_model="mock-echo",
                        provider="mock",
                        routed_tier="small",
                        final_tier="medium" if i == 3 else "small",
                        route_engine="rules",
                        status="error" if i == 4 else "success",
                        http_status=429 if i == 4 else 200,
                        error_type="rate_limited" if i == 4 else None,
                        prompt_tokens=100000,
                        completion_tokens=100000,
                        total_tokens=200000,
                        usage_estimated=False,
                        input_price_per_million=0,
                        output_price_per_million=0,
                        cost=Decimal("0.1") if i < 4 else Decimal("0.05"),
                        latency_ms=50 * (i + 1),
                        stream=False,
                        cache_status="hit_exact" if i == 0 else "miss" if i < 4 else "skip",
                        saved_cost=Decimal("0.2") if i == 0 else Decimal("10"),
                        quality_verdict="accept" if i < 2 else "reject" if i == 2 else None,
                        cascade_steps=2 if i == 3 else 1,
                        cascade_outcome="escalated" if i == 3 else None,
                        request_body={"secret": "PROMPT-MUST-NOT-LEAVE-DB"},
                        response_body={"secret": "RESPONSE-MUST-NOT-LEAVE-DB"},
                    )
                )
        await RollupJob(app.state.database.sessions, app.state.gateway.models).backfill()
        return identities

    return run(client, insert())


def test_analytics_hand_computed_savings_and_pagination(client: TestClient) -> None:
    populate(client)
    auth = admin_headers(client)
    response = client.get("/admin/overview", headers=auth, params=RANGE)
    assert response.status_code == 200, response.text
    current = response.json()["current"]
    assert current["requests"] == 5
    assert Decimal(current["cost"]) == Decimal("0.45")
    # Highest enabled tier is medium; first alias alphabetically is gemini-flash.
    # Each request: 100k*0.30/1M + 100k*2.50/1M = 0.28.
    assert Decimal(current["baseline_cost"]) == Decimal("1.4")
    assert current["baseline_coverage"] == 1
    assert current["baseline_price_source"] == "rollup_estimate"
    assert response.json()["rollup_completed_at"] is not None
    assert Decimal(current["cache_saved_cost"]) == Decimal("0.2")
    assert Decimal(current["routing_cascade_savings"]) == Decimal("0.75")
    assert Decimal(current["total_savings"]) == Decimal("0.95")
    assert current["savings_percent"] == pytest.approx(100 * 0.95 / 1.4)
    assert current["cache_hit_rate"] == 0.25
    assert current["cache_hit_rate_all"] == 0.2
    assert current["quality_pass_rate"] == pytest.approx(2 / 3)
    assert current["error_rate"] == current["escalation_rate"] == 0.2
    assert all(value is None for value in response.json()["delta_percent"].values())
    savings = client.get("/admin/savings", headers=auth, params=RANGE).json()
    assert savings["metrics"] == current
    assert "double counting" in savings["definitions"]["routing_cascade_savings"]
    series = client.get("/admin/timeseries", headers=auth, params={**RANGE, "metric": "cost"})
    assert series.status_code == 200, series.text
    assert Decimal(str(series.json()["data"][0]["value"])) == Decimal(".45")
    dist = client.get(
        "/admin/distribution", headers=auth, params={**RANGE, "by": "tier", "limit": 1}
    )
    assert dist.status_code == 200, dist.text
    assert dist.json()["has_more"] is True
    second = client.get(
        "/admin/distribution", headers=auth, params={**RANGE, "by": "tier", "limit": 1, "offset": 1}
    ).json()
    assert second["data"][0]["group"] != dist.json()["data"][0]["group"]


@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("model", "auto", 5),
        ("provider", "mock", 5),
        ("tier", "medium", 1),
        ("outcome", "rate_limited", 1),
        ("cache_status", "hit_exact", 1),
        ("cascade_outcome", "escalated", 1),
        ("route_engine", "rules", 5),
        ("tenant_id", str(uuid4()), 0),
    ],
)
def test_analytics_filters(client: TestClient, field: str, value: str, expected: int) -> None:
    populate(client)
    response = client.get(
        "/admin/overview", headers=admin_headers(client), params={**RANGE, field: value}
    )
    assert response.status_code == 200, response.text
    assert response.json()["current"]["requests"] == expected


def test_requests_keyset_concurrent_insert_and_no_content(client: TestClient) -> None:
    ids = populate(client)
    auth = admin_headers(client)
    first = client.get("/admin/requests", headers=auth, params={"limit": 2})
    assert first.status_code == 200, first.text
    collected = first.json()["data"]
    cursor = first.json()["next_cursor"]

    # Insert above the cursor: later pages retain every original row exactly once.
    async def insert() -> None:
        app = app_of(client)
        async with app.state.database.sessions.begin() as db:
            original = (await db.scalars(select(RequestLog).limit(1))).one()
            row = {c.name: getattr(original, c.name) for c in RequestLog.__table__.columns}
            row.update(id=uuid4(), created_at=START + timedelta(hours=3))
            db.add(RequestLog(**row))

    run(client, insert())
    while cursor:
        response = client.get(
            "/admin/requests", headers=auth, params={"limit": 2, "cursor": cursor}
        )
        assert response.status_code == 200, response.text
        collected.extend(response.json()["data"])
        cursor = response.json()["next_cursor"]
    assert sorted(row["id"] for row in collected) == sorted(ids)
    assert "PROMPT-MUST-NOT" not in str(collected)
    assert "request_body" not in collected[0]
    detail = client.get(f"/admin/requests/{ids[0]}", headers=auth)
    assert detail.status_code == 200, detail.text
    assert "PROMPT-MUST-NOT" not in detail.text
    assert "RESPONSE-MUST-NOT" not in detail.text
    assert detail.json()["limits_snapshot"] is None
    assert detail.json()["budget_snapshot"] is None
    assert client.get(f"/admin/requests/{uuid4()}", headers=auth).status_code == 404


@pytest.mark.parametrize(
    "params,expected",
    [
        ({"provider": "mock"}, 5),
        ({"model": "none"}, 0),
        ({"tier": "medium"}, 1),
        ({"status": "success"}, 4),
        ({"status": "rate_limited"}, 1),
        ({"status": "error"}, 1),
        ({"cache_status": "hit_exact"}, 1),
        ({"cascade_outcome": "escalated"}, 1),
        ({"route_engine": "rules"}, 5),
        ({"min_latency": "200"}, 2),
        ({"error_type": "rate_limited"}, 1),
        ({"from": START.isoformat(), "to": (START + timedelta(hours=1)).isoformat()}, 0),
    ],
)
def test_request_filters(client: TestClient, params: dict[str, str], expected: int) -> None:
    populate(client)
    response = client.get("/admin/requests", headers=admin_headers(client), params=params)
    assert response.status_code == 200, response.text
    assert len(response.json()["data"]) == expected


def test_auth_audit_and_empty_states(client: TestClient) -> None:
    for endpoint in ("overview", "timeseries", "distribution", "savings", "requests", "audit"):
        assert client.get(f"/admin/{endpoint}").status_code == 401
    seed(client)
    auth = headers(login(client))
    empty = client.get("/admin/overview", headers=auth, params=RANGE).json()
    assert empty["current"]["requests"] == 0
    assert empty["current"]["savings_percent"] is None
    assert empty["current"]["p95_latency_ms"] is None
    for i in range(3):
        assert (
            client.post(
                "/admin/tenants",
                headers={**auth, "X-Admin-Reason": "test reason"},
                json={"name": "Demo", "slug": f"demo-{i}"},
            ).status_code
            == 201
        )
    first = client.get("/admin/audit", headers=auth, params={"limit": 2}).json()
    assert first["next_cursor"]
    assert len(first["data"]) == 2
    assert first["data"][0]["actor"] == "administrator"
    assert first["data"][0]["reason"] == "test reason"
    second = client.get(
        "/admin/audit",
        headers=auth,
        params={
            "cursor": first["next_cursor"],
            "actor": "administrator",
            "outcome": "success",
            "actor_type": "session",
            "target_type": "tenants",
            **RANGE,
        },
    ).json()
    assert second["data"] == []  # Audit timestamps are outside the historical fixture range.
    empty = client.get("/admin/overview", headers=auth, params=RANGE).json()
    assert empty["demo_tenants_present"] is False
    assert second["window"] == {
        "start": "2026-12-01T00:00:00Z",
        "end": "2026-12-02T00:00:00Z",
        "timezone": "UTC",
    }


@pytest.mark.parametrize(
    "params",
    [
        {"from": "2026-12-01T00:30:00Z", "to": "2026-12-02T00:00:00Z"},
        {"from": "2026-12-01T00:00:00Z", "to": "2026-12-01T00:00:00Z"},
        {"from": "2026-01-01T00:00:00Z", "to": "2026-12-01T00:00:00Z"},
        {"from": "2026-12-01T00:00:00", "to": "2026-12-02T00:00:00Z"},
    ],
)
def test_invalid_analytics_ranges(client: TestClient, params: dict[str, str]) -> None:
    result = client.get("/admin/overview", headers=admin_headers(client), params=params)
    assert result.status_code == 400, result.text
    assert result.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "value",
    [
        "!",
        "a" * 301,
        "e30=",
        "WzFd",
        "W251bGwsbnVsbF0=",
        base64.urlsafe_b64encode(b'["2026-01-01", "bad"]').decode(),
    ],
)
def test_invalid_cursors(value: str) -> None:
    with pytest.raises(GatewayError, match="pagination cursor"):
        decode_cursor(value)


def test_cursor_and_percentile_edges() -> None:
    identity = uuid4()
    assert decode_cursor(encode_cursor(START, identity)) == (START, identity)
    assert percentile([0] * 16, 0.95) is None
    assert percentile([0] * 15 + [1], 0.95) is None
    assert percentile([1] * 16, 0.5) == 1
    assert AnalyticsFilters().start < AnalyticsFilters().end


def test_savings_retain_negative_amounts_without_double_counting() -> None:
    row = {name: Decimal(0) for name in COUNTERS}
    row.update({f"bucket_{i}": Decimal(0) for i in range(len(LATENCY_BUCKETS_MS) + 1)})
    row.update(cost=Decimal(2), baseline_cost=Decimal(1), saved_cost=Decimal(".1"))
    result = metrics(row)
    assert result.total_savings == Decimal(-1)
    assert result.routing_cascade_savings == Decimal("-1.1")
    assert result.savings_percent == -100


def test_baseline_coverage_reports_mixed_prices() -> None:
    row = {name: 0 for name in COUNTERS}
    row.update({f"bucket_{i}": 0 for i in range(len(LATENCY_BUCKETS_MS) + 1)})
    row.update(requests=4, baseline_snapshot_requests=1, baseline_estimated_requests=2)
    result = metrics(row)
    assert result.baseline_coverage == 0.75
    assert result.baseline_price_source == "mixed"


def test_request_detail_includes_attempts_cascade_and_judge(client: TestClient) -> None:
    identity = UUID(populate(client)[0])

    async def children() -> None:
        async with app_of(client).state.database.sessions.begin() as db:
            db.add(
                RequestAttempt(
                    request_log_id=identity,
                    attempt_number=1,
                    provider="mock",
                    upstream_model="echo",
                    status="success",
                    http_status=200,
                    latency_ms=20,
                )
            )
            db.add(
                RequestCascadeStep(
                    request_log_id=identity,
                    step_number=1,
                    tier="small",
                    model="mock-echo",
                    tokens=50,
                    prompt_tokens=30,
                    completion_tokens=20,
                    cost=Decimal(".2"),
                    latency_ms=20,
                    verdict="accept",
                    score=1,
                    failed_checks=[],
                    decision="accept",
                    reason="checks_passed",
                )
            )
            db.add(
                JudgeCall(
                    request_log_id=identity,
                    judge_model="mock-echo",
                    tokens=10,
                    cost=Decimal(".1"),
                    latency_ms=5,
                    verdict="accept",
                    deterministic_verdict="accept",
                    score=1,
                    status="success",
                )
            )

    run(client, children())
    response = client.get(f"/admin/requests/{identity}", headers=admin_headers(client))
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["attempts"][0]["upstream_model"] == "echo"
    assert detail["cascade_steps"][0]["decision"] == "accept"
    assert detail["judge_calls"][0]["judge_model"] == "mock-echo"
    assert "PROMPT-MUST-NOT" not in response.text


def test_browser_validation_and_audit_filters(client: TestClient) -> None:
    auth = admin_headers(client)
    for endpoint in ("requests", "audit"):
        assert (
            client.get(
                f"/admin/{endpoint}",
                headers=auth,
                params={"from": RANGE["to"], "to": RANGE["from"]},
            ).status_code
            == 400
        )
        assert (
            client.get(f"/admin/{endpoint}", headers=auth, params={"cursor": "!"}).status_code
            == 400
        )
    created = client.post("/admin/tenants", headers=auth, json={"name": "A", "slug": "a"}).json()
    tenant = created["id"]
    assert (
        client.patch(f"/admin/tenants/{tenant}", headers=auth, json={"name": "B"}).status_code
        == 200
    )
    page = client.get("/admin/audit", headers=auth, params={"limit": 1}).json()
    row = page["data"][0]
    assert row["tenant_id"] == tenant
    for field in (
        "actor",
        "actor_type",
        "action",
        "target_type",
        "target_id",
        "tenant_id",
        "outcome",
    ):
        result = client.get("/admin/audit", headers=auth, params={field: row[field]}).json()
        assert any(item["id"] == row["id"] for item in result["data"])
    next_page = client.get(
        "/admin/audit", headers=auth, params={"cursor": page["next_cursor"]}
    ).json()
    assert next_page["data"][0]["id"] != row["id"]
    naive = base64.urlsafe_b64encode(f'["2026-01-01", "{uuid4()}"]'.encode()).decode()
    with pytest.raises(GatewayError):
        decode_cursor(naive)
    invalid = client.patch("/admin/tenants/not-a-uuid", headers=auth, json={"name": "Invalid"})
    assert invalid.status_code == 400
    rejected = client.get("/admin/audit", headers=auth, params={"outcome": "error"}).json()
    assert rejected["data"][0]["tenant_id"] is None


def test_previous_period_deltas_and_grouped_series(client: TestClient) -> None:
    populate(client)
    auth = admin_headers(client)

    async def previous() -> None:
        app = app_of(client)
        async with app.state.database.sessions.begin() as db:
            original = (await db.scalars(select(RequestLog).limit(1))).one()
            data = {c.name: getattr(original, c.name) for c in RequestLog.__table__.columns}
            data.update(id=uuid4(), created_at=START - timedelta(hours=1))
            db.add(RequestLog(**data))
        await RollupJob(app.state.database.sessions, app.state.gateway.models).backfill()

    run(client, previous())
    result = client.get("/admin/overview", headers=auth, params=RANGE).json()
    assert result["delta_percent"]["requests"] == 400
    assert result["previous"]["requests"] == 1
    series = client.get(
        "/admin/timeseries",
        headers=auth,
        params={**RANGE, "group_by": "tier", "limit": 1, "interval": "day"},
    ).json()
    assert series["has_more"] and series["data"][0]["group"]
