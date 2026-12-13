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
from unittest.mock import patch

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


def test_real_request_metrics(settings: Settings, auth: dict[str, str]) -> None:
    settings.metrics_enabled = True
    settings.metrics_mode = "route"
    settings.server_timing_enabled = True
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers=auth,
            json={"model": "mock-echo", "messages": [{"role": "user", "content": "hello"}]},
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
    observer.configure_tenants([f"tenant-{i}" for i in range(1000)], 50)
    assert len(observer.tenants) == 50
    assert reason("secret prompt") == "other"
    for index in range(1000):
        a = SimpleNamespace(
            request=SimpleNamespace(model=f"unknown-{index}", stream=False),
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


def test_multiprocess(tmp_path: Path) -> None:
    script = """
import asyncio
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
        assert 'llmgw_http_inflight 1.0' in r.text
asyncio.run(run())
"""
    subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path)},
        check=True,
        timeout=20,
    )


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
    assert value(m, "judge_calls_total", result="error") == 1
    assert value(m, "metrics_errors_total") == 0
    a.error = SimpleNamespace(status_code=503)
    a.execution.attempts = []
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
