import asyncio
import gc
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from prometheus_client import generate_latest
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app
from app.observability.metrics import ALLOWED_LABELS, CATALOG, NULL, Child, Metrics
from app.observability.observer import Observer, reason
from app.observability.runtime import Exposure, Runtime
from app.observability.timing import CURRENT, Timing, mark


def value(metrics: Metrics, name: str, **labels: str) -> float:
    result = metrics.registry.get_sample_value("llmgw_" + name, labels)
    assert result is not None, (name, labels)
    return result


def test_every_family_and_safety() -> None:
    metrics = Metrics()
    for name, (kind, labels) in CATALOG.items():
        assert set(labels) <= ALLOWED_LABELS
        assert not set(labels) & {"request_id", "user", "tag", "api_key", "prompt", "entry"}
        child = metrics.bind(name, *("test" for _ in labels))
        if kind == "histogram":
            child.observe(0.01)
        elif kind == "gauge":
            child.inc()
            child.dec()
            child.set(2)
        else:
            child.inc()
        assert child is metrics.bind(name, *("test" for _ in labels))
    assert metrics.bind("missing") is NULL
    assert metrics.bind("requests", "wrong") is NULL
    errors = metrics.errors
    broken = Child(object(), errors)
    for operation in (broken.inc, broken.dec, lambda: broken.set(1), lambda: broken.observe(1)):
        operation()
    assert value(metrics, "metrics_errors_total") == 7
    Child()._error()
    small = Metrics(series_budget=1)
    assert small.bind("http_inflight") is NULL
    disabled = Metrics(False)
    assert disabled.bind("anything") is NULL
    NULL.inc()
    NULL.dec()
    NULL.set(1)
    NULL.observe(1)
    assert not list(disabled.registry.collect())


def test_stages() -> None:
    metrics = Metrics()
    before = perf_counter()
    timing = Timing(metrics)
    token = CURRENT.set(timing)
    try:
        mark("route")
        mark("admission")
        mark("cache_lookup")
        mark("execute")
        mark("evaluate")
        mark("settle")
        mark("log_enqueue")
        timing.finish()
        assert 0 <= sum(timing.durations) <= perf_counter() - before
        assert "execute;dur=" in timing.header()
        mark("invalid")
        assert value(metrics, "metrics_errors_total") == 1
    finally:
        CURRENT.reset(token)
    mark("invalid")


@pytest.mark.parametrize("enabled", [True, False])
async def test_runtime_probes(enabled: bool) -> None:
    metrics = Metrics(enabled)
    runtime = Runtime(metrics, Settings(metrics_mode="route"))
    previous = len(gc.callbacks)
    await runtime.start()
    if enabled:
        assert len(gc.callbacks) == previous + 1
        runtime.gc_callback("start", {"generation": 2})
        runtime.gc_callback("stop", {"generation": 2})
        runtime.gc_callback("stop", {"generation": 99})
        assert value(metrics, "gc_pause_seconds_count", generation="2") >= 1
        with patch(
            "app.observability.runtime.asyncio.sleep", side_effect=[None, asyncio.CancelledError]
        ):
            with pytest.raises(asyncio.CancelledError):
                await runtime.probe()
        assert value(metrics, "event_loop_lag_seconds_count") >= 1
    await runtime.close()
    assert len(gc.callbacks) == previous


async def test_exposure_errors_and_separate_listener() -> None:
    metrics = Metrics()
    metrics.bind("http_inflight").set(1)
    runtime = Runtime(metrics, Settings(metrics_port=0))
    await runtime.start()
    try:
        assert runtime.socket is not None
        port = runtime.socket.getsockname()[1]
        for _ in range(20):
            if runtime.server and runtime.server.started:
                break
            await asyncio.sleep(0.01)
        async with httpx.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{port}/metrics")
        assert response.status_code == 200
        assert "llmgw_http_inflight" in response.text
    finally:
        await runtime.close()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=Exposure(metrics)), base_url="http://test"
    ) as client:
        assert (await client.get("/bad")).status_code == 404
        with patch("app.observability.runtime.generate_latest", side_effect=RuntimeError):
            assert (await client.get("/metrics")).status_code == 503
    runtime = Runtime(metrics, Settings())
    with patch("app.observability.runtime.ProcessCollector", side_effect=RuntimeError):
        await runtime.start()
    await runtime.close()


@pytest.mark.parametrize("token,status", [(None, 401), ("bad", 401), ("secret", 200)])
def test_route_exposure(settings: Settings, token: str | None, status: int) -> None:
    settings.metrics_enabled = True
    settings.metrics_mode = "route"
    settings.metrics_token = SecretStr("secret")
    with TestClient(create_app(settings)) as client:
        response = client.get(
            "/metrics", headers={"Authorization": "Bearer " + token} if token else {}
        )
        assert response.status_code == status
        if status == 200:
            assert response.headers["content-type"].startswith("text/plain")
            assert "llmgw_build_info" in response.text


def test_unconfigured_route_cannot_be_unlocked(settings: Settings) -> None:
    settings.metrics_enabled = True
    settings.metrics_mode = "route"
    settings.metrics_token = None
    with TestClient(create_app(settings)) as client:
        assert (
            client.get(
                "/metrics", headers={"Authorization": "Bearer disabled-unconfigured-token"}
            ).status_code
            == 401
        )


@pytest.fixture
def without_cache_entry_sampling(monkeypatch: pytest.MonkeyPatch) -> None:
    # The startup database sample shares the error counter with request instrumentation.
    monkeypatch.setattr(Observer, "sample_entries", AsyncMock())


@pytest.mark.parametrize("stream", [False, True])
def test_real_request_metrics(
    settings: Settings, auth: dict[str, str], stream: bool, without_cache_entry_sampling: None
) -> None:
    settings.metrics_enabled = True
    settings.metrics_mode = "route"
    settings.metrics_tenant_label = True
    settings.server_timing_enabled = True
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers=auth,
            json={
                "model": "mock-echo",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": stream,
            },
        )
        assert response.status_code == 200
        assert "Server-Timing" in response.headers
        metrics = app.state.prometheus
        assert (
            value(
                metrics,
                "http_requests_total",
                endpoint="/v1/chat/completions",
                method="POST",
                status_class="2xx",
            )
            == 1
        )
        assert value(metrics, "http_inflight") == 0
        assert value(metrics, "gateway_overhead_seconds_count", model="mock-echo") == 1
        assert value(metrics, "ttft_seconds_count", model="mock-echo") == int(stream)
        assert value(metrics, "ttft_overhead_seconds_count", model="mock-echo") == int(stream)
        assert value(metrics, "stage_duration_seconds_count", stage="auth") == 1
        health = client.get("/healthz")
        assert "Server-Timing" not in health.headers
        assert value(metrics, "stage_duration_seconds_count", stage="auth") == 1
        assert value(metrics, "metrics_errors_total") == 0
        response = client.post("/v1/chat/completions", json={"model": "mock-echo", "messages": []})
        assert response.status_code >= 400
        app.state.observer.sample(app.state)
        app.state.observer.request(object())
        app.state.observer.sample(object())
        assert value(metrics, "metrics_errors_total") == 2


def test_disabled_request(settings: Settings, auth: dict[str, str]) -> None:
    settings.metrics_enabled = False
    settings.metrics_mode = "route"
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers=auth,
            json={"model": "mock-echo", "messages": [{"role": "user", "content": "hello"}]},
        )
        assert response.status_code == 200
        assert "Server-Timing" not in response.headers
        assert client.get("/metrics").status_code == 404
        assert not list(app.state.prometheus.registry.collect())


def test_bounded_unknown_models_and_tenants() -> None:
    metrics = Metrics()
    observer = Observer(metrics, ["mock"], [("mock", "mock", "mock")])
    assert (
        metrics.exposition_registry.get_sample_value(
            "llmgw_circuit_state", {"deployment": "mock", "model": "mock"}
        )
        == 0
    )
    observer.configure_tenants([f"tenant-{i}" for i in range(1000)], 50)
    assert len(observer.tenants) == 50
    assert reason("secret prompt") == "other"
    for index in range(1000):
        a = SimpleNamespace(
            request=SimpleNamespace(
                model=f"unknown-{index}",
                stream=False,
                user=f"user-{index}",
                tags=[f"tag-{index}"],
                prompt=f"secret-prompt-{index}",
            ),
            model=None,
            cache=None,
            error=None,
            execution=None,
            cascade_steps=[],
            started=perf_counter(),
            ttft=None,
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=2),
            context=SimpleNamespace(tenant_slug=f"tenant-{index}"),
            cascade_outcome="none",
            route=None,
            quality=None,
            judge_rows=[],
        )
        observer.request(a)
    assert value(metrics, "tenant_requests_total", tenant="other") == 950
    assert value(metrics, "metrics_errors_total") == 0
    samples = [s for family in metrics.registry.collect() for s in family.samples]
    assert len(samples) < 6000
    assert len({s.labels["tenant"] for s in samples if "tenant" in s.labels}) == 51
    payload = generate_latest(metrics.registry)
    assert b"unknown-" not in payload
    assert b"secret prompt" not in payload
    assert all(prefix not in payload for prefix in (b"user-", b"tag-", b"secret-prompt-"))
    observer.configure_tenants([], 50)
    observer.request(a)
    assert value(metrics, "tenant_requests_total", tenant="other") == 951


def test_multiprocess(tmp_path: Path) -> None:
    script = """
import asyncio
import os
from pathlib import Path
import httpx
from app.observability.metrics import Metrics
from app.observability.runtime import Exposure
m = Metrics()
m.bind('http_inflight').inc()
async def run():
    transport = httpx.ASGITransport(app=Exposure(m))
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as c:
        r = await c.get('/metrics')
        assert r.status_code == 200
        assert 'llmgw_http_inflight ' + os.environ['EXPECTED'] + '.0' in r.text
asyncio.run(run())
Path(os.environ["PROMETHEUS_MULTIPROC_DIR"], "pid-"+os.environ["EXPECTED"]).write_text(
    str(os.getpid())
)
"""
    for expected in ("1", "2"):
        subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path), "EXPECTED": expected},
            check=True,
            timeout=20,
        )
    from prometheus_client import CollectorRegistry, multiprocess

    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry, path=str(tmp_path))  # type: ignore[no-untyped-call]
    assert registry.get_sample_value("llmgw_http_inflight") == 2
    first_pid = int((tmp_path / "pid-1").read_text())
    multiprocess.mark_process_dead(first_pid, path=str(tmp_path))  # type: ignore[no-untyped-call]
    assert registry.get_sample_value("llmgw_http_inflight") == 1


def test_catalog_serializable() -> None:
    assert json.loads(json.dumps(CATALOG))


def test_configuration_artifacts() -> None:
    root = Path(__file__).resolve().parents[2] / "observability"
    if not root.exists():
        pytest.skip("Repository-level artifacts are validated in the CI checkout")
    known = {
        "llmgw_" + name + suffix
        for name, (kind, _) in CATALOG.items()
        for suffix in (
            ("_total", "_created")
            if kind == "counter"
            else ("_bucket", "_count", "_sum", "_created")
            if kind == "histogram"
            else ("",)
        )
    }
    rules = yaml.safe_load((root / "prometheus/alerts.yml").read_text())
    entries = [rule for group in rules["groups"] for rule in group["rules"]]
    known.update(rule["record"] for rule in entries if "record" in rule)
    expressions = [rule["expr"] for rule in entries]
    dashboards = list((root / "grafana/dashboards").glob("*.json"))
    assert len(dashboards) == 6
    for path in dashboards:
        dashboard = json.loads(path.read_text())
        assert dashboard["panels"]
        expressions.extend(
            target["expr"] for panel in dashboard["panels"] for target in panel.get("targets", [])
        )
    for expression in expressions:
        referenced = set(re.findall(r"llmgw[_:][a-zA-Z0-9_:]+", expression))
        assert referenced <= known, (expression, referenced - known)
    for rule in entries:
        if "alert" in rule:
            assert rule["labels"]["severity"] in ("info", "warning", "critical")
            assert rule["annotations"]["runbook"]


def test_logging_correlation_and_throttle() -> None:
    from app.core.logging import JsonFormatter, WarningThrottle
    from app.observability.correlation import CONTEXT, update

    formatter = JsonFormatter(["secret"])
    token = CONTEXT.set({"request_id": "req"})
    try:
        update(tenant_slug="tenant", model_alias="mock", cascade_outcome="accepted")
        record = logging.LogRecord("gateway", logging.INFO, "", 1, "secret", (), None)
        result = json.loads(formatter.format(record))
        assert result["tenant_slug"] == "tenant"
        assert result["model_alias"] == "mock"
        assert result["event"] == "[REDACTED]"
        record.levelno = logging.WARNING
        throttle = WarningThrottle()
        assert throttle.filter(record)
        assert not throttle.filter(record)
        for index in range(130):
            record.msg = str(index)
            assert throttle.filter(record)
        record.levelno = logging.ERROR
        assert throttle.filter(record)
    finally:
        CONTEXT.reset(token)
    update(tenant_slug="outside")


def test_observer_complete_metadata() -> None:
    from decimal import Decimal

    from app.services.executor import Attempt

    m = Metrics()
    observer = Observer(m, ["mock"], [("mock", "mock", "mock")])
    observer.configure_tenants(["tenant"], 1)
    target = SimpleNamespace(
        provider="mock", tier="small", input_price_per_1m=Decimal(1), output_price_per_1m=Decimal(2)
    )
    a = SimpleNamespace(
        request=SimpleNamespace(model="mock", stream=True),
        model=target,
        cache=SimpleNamespace(
            status="hit_semantic",
            reason="cache_disabled",
            freshness_class="stable",
            entry=SimpleNamespace(
                original_cost=Decimal("0.1"),
                response=SimpleNamespace(usage=SimpleNamespace(total_tokens=4)),
            ),
        ),
        error=None,
        execution=SimpleNamespace(
            attempts=[
                Attempt(1, "mock", "mock", error_type="provider_timeout", deployment_id="mock"),
                Attempt(2, "mock", "mock", status="success", deployment_id="mock"),
            ],
            fallback_used=True,
            upstream_ttft_seconds=0.001,
        ),
        cascade_steps=[{"prompt_tokens": 1, "completion_tokens": 2, "cost": Decimal("0.01")}],
        started=perf_counter(),
        ttft=3,
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=2),
        context=SimpleNamespace(tenant_slug="tenant", routing_mode="shadow"),
        cascade_outcome="escalated_unreserved",
        route=SimpleNamespace(engine="rules", routed_tier="small", policy="cost", latency_us=10),
        quality=SimpleNamespace(
            verdict="reject",
            latency_us=10,
            checks=[SimpleNamespace(status="fail", name="arithmetic")],
        ),
        judge_rows=[{"score": None, "cost": "0.001"}, {"score": 1, "cost": "0.001"}],
    )
    observer.request(a)
    assert value(m, "retries_total", reason="provider_timeout") == 1
    assert value(m, "saved_cost_total", model="mock") == 0.1
    assert value(m, "escalations_total") == 1
    assert value(m, "metrics_errors_total") == 0
    a.error = SimpleNamespace(status_code=503)
    a.execution.attempts = []
    a.execution.all_deployments_open = True
    observer.request(a)
    assert value(m, "all_open_total", model="mock") == 1
    assert value(m, "tenant_rejections_total", tenant="tenant") == 1


def test_bind_rejects_unbounded_values() -> None:
    m = Metrics()
    for index in range(1000):
        m.bind("failed_checks", str(index)).inc()
        m.bind("freshness", str(index)).inc()
        m.bind("quality_verdicts", str(index), str(index), str(index)).inc()
    assert value(m, "failed_checks_total", reason="other") == 1000
    assert len(m.children) < 20


def test_context_facade_defensive_paths() -> None:
    from app.observability.context import METRICS, child, gauge, inc, observe

    metrics = Metrics()
    token = METRICS.set(metrics)
    try:
        gauge("http_inflight", 3)
        inc("metrics_errors", amount=0)
        observe("db_acquire_seconds", 0.01)
        with patch.object(metrics, "bind", side_effect=RuntimeError):
            assert child("anything", ()) is NULL
        assert value(metrics, "metrics_errors_total") == 1
    finally:
        METRICS.reset(token)


async def test_observer_sampling_failures() -> None:
    from unittest.mock import AsyncMock

    m = Metrics()
    observer = Observer(m, ["mock"], [])
    await observer.select_tenants(object(), 50)
    await observer.sample_entries(object())
    with (
        patch.object(observer, "sample"),
        patch.object(observer, "sample_entries", new=AsyncMock()),
    ):
        with patch("app.observability.observer.asyncio.sleep", side_effect=asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await observer.run(object())
    assert value(m, "metrics_errors_total") == 2


async def test_middleware_defensive_paths(settings: Settings) -> None:
    from app.observability.middleware import MetricsMiddleware, bind_http

    m = Metrics()
    state = SimpleNamespace(
        settings=settings,
        prometheus=m,
        metrics_endpoints={"other"},
        http_metrics=bind_http(m, {"other"}),
        http_inflight=m.bind("http_inflight"),
        observer=SimpleNamespace(request=lambda a: None),
    )
    scope = {
        "type": "http",
        "path": "/unknown/123",
        "method": "custom",
        "app": SimpleNamespace(state=state),
        "headers": [],
    }

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b""}

    async def send(message: object) -> None:
        pass

    async def application(scope: object, receive: object, send: object) -> None:
        pass

    # No HTTP state is required for non-HTTP scopes.
    await MetricsMiddleware(application)({"type": "websocket"}, receive, send)
    await Exposure(m)({"type": "websocket"}, receive, send)
    await MetricsMiddleware(application)(scope, receive, send)
    scope["path"] = "/v1/chat/completions"
    with patch("app.observability.middleware.Timing.finish", side_effect=RuntimeError):
        await MetricsMiddleware(application)(scope, receive, send)
    assert value(m, "metrics_errors_total") == 1


async def test_runtime_shutdown_timeout() -> None:
    runtime = Runtime(Metrics(), Settings(metrics_mode="route"))
    runtime.server = SimpleNamespace(started=True, should_exit=False)  # type: ignore[assignment]
    task = asyncio.create_task(asyncio.sleep(100), name="metrics-server")
    runtime.tasks.append(task)
    with patch("app.observability.runtime.asyncio.wait_for", side_effect=TimeoutError):
        await runtime.close()
    assert task.cancelled()


def test_sample_all_background_counters() -> None:
    from collections import Counter

    from app.services.health import Health

    m = Metrics()
    observer = Observer(m, ["mock"], [("mock", "mock", "mock")])
    queue: asyncio.Queue[object] = asyncio.Queue()
    queue.put_nowait(object())
    counters = Counter({"queue_drops": 2, "semantic_shed": 3, "lookup_timeouts": 4})
    redis = SimpleNamespace(
        counters=Counter({"errors:timeout": 1, "fail_open": 1}), blocked_until=0
    )
    state = SimpleNamespace(
        usage_logger=SimpleNamespace(
            queue=queue, dropped_records=1, quality=SimpleNamespace(queue=queue, dropped=1)
        ),
        cache=SimpleNamespace(
            queue=queue,
            counters=counters,
            raw_embedder=SimpleNamespace(scheduler=SimpleNamespace(queued=1)),
            semantic_guard=SimpleNamespace(open_fraction=lambda: 0.5),
        ),
        limits=SimpleNamespace(
            pending=[1],
            background=None,
            counters=Counter(
                {"top_up:ok": 2, "top_up:rate_limited": 1, "top_up:skipped_redis_error": 1}
            ),
        ),
        redis=redis,
        database=SimpleNamespace(
            engine=SimpleNamespace(pool=SimpleNamespace(checkedout=lambda: 2))
        ),
        gateway=SimpleNamespace(
            health=SimpleNamespace(
                states={
                    "mock": Health(
                        state="OPEN", counters=Counter({"CLOSED->OPEN": 1, "last_resort": 1})
                    )
                }
            )
        ),
    )
    observer.sample(state)
    assert value(m, "top_up_total", result="granted") == 2
    assert value(m, "top_up_total", result="blocked_limit") == 1
    assert value(m, "top_up_total", result="skipped_redis_error") == 1
    assert value(m, "redis_errors_total", reason="timeout") == 1
    assert value(m, "queue_drops_total", queue="cache") == 2
    assert value(m, "circuit_transitions_total", deployment="mock") == 1
    state.gateway.health.states.clear()
    state.limits.background = redis
    state.cache.raw_embedder.scheduler = None
    observer.sample(state)
    assert value(m, "metrics_errors_total") == 0


@pytest.mark.parametrize(
    "failure", ["timeout", "rate_limit", "unavailable", "bad_request", "auth_error"]
)
def test_mock_error_flow_metrics(
    settings: Settings, auth: dict[str, str], failure: str, without_cache_entry_sampling: None
) -> None:
    settings.metrics_enabled = True
    settings.metrics_mode = "route"
    settings.retry_base_delay_ms = 0
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={**auth, "X-Mock-Failure": failure},
            json={"model": "mock-echo", "messages": [{"role": "user", "content": "hello"}]},
        )
        assert response.status_code >= 400
        m = app.state.prometheus
        assert (
            value(
                m,
                "requests_total",
                model="mock-echo",
                provider="mock",
                status="error",
                stream="false",
                cache_status="skipped",
            )
            == 1
        )
        assert value(m, "metrics_errors_total") == 0


@pytest.mark.parametrize("fail_open", [True, False])
def test_top_up_real_flow_metrics(
    settings: Settings, auth: dict[str, str], fail_open: bool
) -> None:
    from test_quality_cascade import test_top_up_redis_error_headers_and_rows

    settings.metrics_enabled = True
    settings.metrics_mode = "route"
    settings.redis_command_timeout = 1
    app = create_app(settings)
    with TestClient(app) as client:
        test_top_up_redis_error_headers_and_rows(client, auth, fail_open)
        app.state.observer.sample(app.state)
        expected = "escalated_unreserved" if fail_open else "escalation_blocked"
        assert value(app.state.prometheus, "cascade_outcomes_total", result=expected) == 1
        assert (
            value(
                app.state.prometheus,
                "quality_verdicts_total",
                tier="small",
                model="other",
                result="reject",
            )
            == 1
        )
        assert value(
            app.state.prometheus,
            "quality_verdicts_total",
            tier="medium",
            model="other",
            result="accept",
        ) == int(fail_open)
        assert (
            value(
                app.state.prometheus,
                "top_up_total",
                result=("skipped_redis_error" if fail_open else "blocked_redis_error"),
            )
            == 1
        )


@pytest.mark.parametrize("judgment", ['{"verdict":"accept","score":5,"reason":"ok"}', "invalid"])
def test_judge_real_flow_metrics(settings: Settings, auth: dict[str, str], judgment: str) -> None:
    from test_quality_runtime import test_judge_outcomes_and_injection

    settings.metrics_enabled = True
    settings.metrics_mode = "route"
    settings.redis_command_timeout = 1
    app = create_app(settings)
    with TestClient(app) as client:
        test_judge_outcomes_and_injection(client, auth, judgment, "accepted")
        result = "error" if judgment == "invalid" else "success"
        assert value(app.state.prometheus, "judge_calls_total", result=result) >= 1


async def test_budget_observation_and_rejections(settings: Settings) -> None:
    from collections import Counter
    from decimal import Decimal
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.core.auth import AuthContext
    from app.core.errors import GatewayError
    from app.observability.context import METRICS
    from app.schemas.chat import ChatRequest
    from app.services.limits import LimitService

    metrics = Metrics()
    observer = Observer(metrics, ["mock-echo"], [])
    observer.configure_tenants(["test"], 50)
    settings.metrics_tenant_label = True
    service = object.__new__(LimitService)
    service.settings = settings
    service.counters = Counter()
    ctx = AuthContext(uuid4(), "test", uuid4(), None, monthly_budget=Decimal(1))
    request = ChatRequest.model_validate(
        {"model": "mock-echo", "messages": [{"role": "user", "content": "hi"}]}
    )
    token = METRICS.set(metrics)
    try:
        for spent in (50000000, "invalid"):
            with (
                patch.object(service, "estimate", return_value=(10, 1)),
                patch.object(
                    service,
                    "combined",
                    new=AsyncMock(
                        return_value=["ok", [1, 0, 0, [[0, 0, 0]] * 4], ["ok", spent, 0, "warning"]]
                    ),
                ),
            ):
                await service.admit(ctx, request, "mock-echo", uuid4())
        assert value(metrics, "budget_ratio", tenant="test") == 0.5
        assert value(metrics, "metrics_errors_total") == 1
        for outcome, code in (("blocked", 0), ("rate_limited", 1)):
            with (
                patch.object(service, "estimate", return_value=(10, 1)),
                patch.object(
                    service,
                    "combined",
                    new=AsyncMock(return_value=[outcome, [0, code, 1, [[0, 0, 0]] * 4], []]),
                ),
            ):
                with pytest.raises(GatewayError):
                    await service.admit(ctx, request, "mock-echo", uuid4())
        assert value(metrics, "budget_events_total", reason="budget_exceeded") == 1
        assert value(metrics, "rate_limit_rejections_total", scope="key", limit_type="rpm") == 1
    finally:
        METRICS.reset(token)


async def test_empty_multiprocess_exposition(tmp_path: Path) -> None:
    metrics = Metrics()
    with patch.dict(os.environ, {"PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=Exposure(metrics)), base_url="http://test"
        ) as client:
            assert (await client.get("/metrics")).status_code == 200


async def test_separate_listener_restarts_with_keepalive_client() -> None:
    first = Runtime(Metrics(), Settings(metrics_port=0))
    await first.start()
    assert first.socket is not None
    port = first.socket.getsockname()[1]
    second = Runtime(Metrics(), Settings(metrics_port=port))
    async with httpx.AsyncClient() as client:
        try:
            for _ in range(100):
                if first.server and first.server.started:
                    break
                await asyncio.sleep(0.01)
            assert (await client.get(f"http://127.0.0.1:{port}/metrics")).status_code == 200
            # Server closes first, while the client retains its idle connection.
            await first.close()
            await second.start()
            for _ in range(100):
                if second.server and second.server.started:
                    break
                await asyncio.sleep(0.01)
            assert (await client.get(f"http://127.0.0.1:{port}/metrics")).status_code == 200
            assert value(second.metrics, "metrics_errors_total") == 0
        finally:
            await first.close()
            await second.close()


def test_timing_header_failure_is_contained(
    settings: Settings, auth: dict[str, str], without_cache_entry_sampling: None
) -> None:
    settings.metrics_enabled = True
    settings.metrics_mode = "route"
    settings.server_timing_enabled = True
    app = create_app(settings)
    with TestClient(app) as client, patch.object(Timing, "header", side_effect=RuntimeError):
        response = client.post(
            "/v1/chat/completions",
            headers=auth,
            json={"model": "mock-echo", "messages": [{"role": "user", "content": "hello"}]},
        )
        assert response.status_code == 200
        assert "Server-Timing" not in response.headers
        assert value(app.state.prometheus, "metrics_errors_total") == 1


def test_redis_admission_and_settlement_are_distinct() -> None:
    from app.observability.context import METRICS
    from app.services.redis_metrics import OPERATION, RedisMetrics

    metrics = Metrics()
    token = METRICS.set(metrics)
    operation = OPERATION.set("combined")
    try:
        diagnostics = RedisMetrics()
        diagnostics.record("EVALSHA", 1, "admission")
        diagnostics.record("EVALSHA", 2, "settle")
        assert value(metrics, "redis_duration_seconds_sum", stage="admission") == 0.001
        assert value(metrics, "redis_duration_seconds_sum", stage="settle") == 0.002
        assert diagnostics.commands["combined:EVALSHA"] == 2
    finally:
        OPERATION.reset(operation)
        METRICS.reset(token)


async def test_monitor_restores_request_correlation() -> None:
    from app.observability.correlation import CONTEXT
    from app.quality.evaluator import EvaluationInput, Evaluator
    from app.quality.monitor import QualityMonitor

    seen: list[dict[str, str]] = []
    monitor = QualityMonitor(Evaluator(), lambda row: seen.append((CONTEXT.get() or {}).copy()))
    monitor.start()
    monitor.submit(
        {"id": "job", "requested_model": "mock"}, EvaluationInput(("Hi",)), "Hello", "stop", 1
    )
    await monitor.queue.join()
    await monitor.close()
    assert seen[0]["request_id"] == "job"
    assert seen[0]["model_alias"] == "mock"
    assert CONTEXT.get() is None
