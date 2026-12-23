"""Run bounded mock-only probes against a disposable production Compose project."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx

from scripts.performance import evidence as performance_evidence
from scripts.performance import percentiles

ROOT = Path(__file__).resolve().parents[2]
CHAT = {
    "model": "qualification",
    "max_tokens": 5,
    "temperature": 0,
    "messages": [{"role": "user", "content": "one two"}],
}


class BackgroundTraffic:
    """A small, paced diagnostic workload for isolated dependency stops."""

    def __init__(
        self,
        base_url: str,
        headers: dict[str, str],
        rps: int,
        mock_fault: str | None = None,
        streaming: bool = False,
    ) -> None:
        self.base_url = base_url
        self.headers = headers
        self.period = 4 / rps
        self.phase = "before"
        self.stop = threading.Event()
        self.rows: list[dict[str, Any]] = []
        self.began = time.monotonic()
        self.mock_fault = mock_fault
        self.streaming = streaming

    def worker(self, index: int) -> None:
        if self.stop.wait(self.period * index / 4):
            return
        with httpx.Client(base_url=self.base_url, timeout=3, trust_env=False) as client:
            while not self.stop.is_set():
                phase = self.phase
                started = time.monotonic()
                row: dict[str, Any] = {"phase": phase, "started_seconds": started - self.began}
                try:
                    headers = self.headers.copy()
                    if phase == "during" and self.mock_fault:
                        headers["X-Mock-Failure"] = self.mock_fault
                    body = {
                        **CHAT,
                        "stream": self.streaming,
                        "model": "primary-probe" if self.mock_fault else CHAT["model"],
                    }
                    response = client.post("/v1/chat/completions", headers=headers, json=body)
                    row.update(
                        status=response.status_code, id=response.headers.get("X-Gateway-Request-ID")
                    )
                    if not response.is_success:
                        row["error"] = response.json().get("error", {}).get("code")
                    elif self.streaming and "data: [DONE]" not in response.text:
                        row["error"] = "incomplete_stream"
                except (httpx.HTTPError, ValueError) as exc:
                    row.update(status=None, error=type(exc).__name__)
                row["elapsed_ms"] = (time.monotonic() - started) * 1000
                row["phase_at_completion"] = self.phase
                self.rows.append(row)
                self.stop.wait(max(0, self.period - (time.monotonic() - started)))

    def results(self) -> dict[str, Any]:
        groups = {}
        for phase in ("before", "during", "after"):
            rows = [row for row in self.rows if row["phase"] == phase]
            groups[phase] = {
                "requests": len(rows),
                "successes": sum(row["status"] == 200 and not row.get("error") for row in rows),
                "crossed_phase": sum(row["phase_at_completion"] != phase for row in rows),
                "http_statuses": dict(Counter(str(row["status"]) for row in rows)),
                "errors": dict(Counter(str(row["error"]) for row in rows if row.get("error"))),
                "successful_latency_ms": percentiles(
                    [
                        row["elapsed_ms"]
                        for row in rows
                        if row["status"] == 200 and not row.get("error")
                    ]
                ),
            }
        return {
            "windows": groups,
            "samples": sorted(self.rows, key=lambda row: row["started_seconds"]),
        }


def wait_response(client: httpx.Client, path: str, status: int) -> float:
    start = time.monotonic()
    while time.monotonic() - start < 30:
        try:
            if client.get(path).status_code == status:
                return round(time.monotonic() - start, 3)
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for HTTP {status} on {path}")


def provision(client: httpx.Client, admin: dict[str, str], slug: str) -> tuple[str, dict[str, str]]:
    result = client.post("/admin/tenants", headers=admin, json={"name": slug, "slug": slug})
    assert result.status_code == 201, result.status_code
    identity = str(result.json()["id"])
    result = client.post(f"/admin/tenants/{identity}/keys", headers=admin, json={"name": "probe"})
    assert result.status_code == 201, result.status_code
    return identity, {"Authorization": "Bearer " + str(result.json()["key"])}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--port", type=int, default=18410)
    parser.add_argument("--peer-port", type=int, default=18411)
    parser.add_argument("--requests", type=int, default=80, choices=range(1, 1001), metavar="COUNT")
    parser.add_argument(
        "--redis-timeout", type=float, help="Override Redis timeouts for a functional-only run"
    )
    parser.add_argument("--traffic-rps", type=int, default=0, choices=range(0, 41), metavar="RPS")
    parser.add_argument("--traffic-window", type=float, default=5)
    parser.add_argument("--admission-diagnostics", action="store_true")
    parser.add_argument("--accounting", action="store_true")
    parser.add_argument("--failure-checks", action="store_true")
    args = parser.parse_args()
    if args.redis_timeout is not None and not 0 < args.redis_timeout <= 1:
        parser.error("--redis-timeout must be greater than zero and at most one second")
    if not 1 <= args.traffic_window <= 60:
        parser.error("--traffic-window must be 1–60 seconds")
    project = "hardening-" + uuid4().hex[:10]
    peer = project + "-peer"
    checks: dict[str, Any] = {}
    scenarios: list[dict[str, object]] = []
    evidence = {
        "redis_timeout_override_seconds": args.redis_timeout,
        "checks": checks,
        "failure_scenarios": scenarios,
    }
    if args.traffic_rps:
        evidence["experiment"] = performance_evidence(
            "resilience-dependencies",
            "B",
            {
                "gateway_location": "isolated production Compose; load client on host",
                "target_rps": args.traffic_rps,
                "traffic_window_seconds": args.traffic_window,
                "fixture": "four isolated synthetic tenants",
            },
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="gateway-hardening-") as folder:
        directory = Path(folder)
        env_file, password_file, models = (
            directory / f for f in ("runtime", "password", "models.yml")
        )
        password = secrets.token_urlsafe(36)
        token = secrets.token_urlsafe(36)
        password_file.write_text(password, encoding="ascii")
        env_file.write_text(
            f"ADMIN_TOKEN={token}\nKEY_HASH_SECRET={secrets.token_urlsafe(36)}\n"
            f"DATABASE_URL=postgresql+asyncpg://gateway:{password}@postgres:5432/gateway\n",
            encoding="ascii",
        )
        if args.redis_timeout is not None:
            with env_file.open("a", encoding="ascii") as runtime:
                for name in (
                    "REDIS_COMMAND_TIMEOUT",
                    "REDIS_CONNECT_TIMEOUT",
                    "CACHE_COMMAND_TIMEOUT",
                ):
                    runtime.write(f"{name}={args.redis_timeout}\n")
        models.write_text(
            "models:\n"
            "  - name: qualification\n    provider: mock\n    upstream_model: echo\n"
            "    input_price_per_1m: 1\n    output_price_per_1m: 2\n"
            "    tier: small\n    context_window: 8192\n    enabled: true\n"
            "  - name: fallback-probe\n    provider: mock\n    upstream_model: echo:unavailable\n"
            "    input_price_per_1m: 1\n    output_price_per_1m: 2\n"
            "    tier: small\n    context_window: 8192\n    enabled: true\n"
            "    fallbacks: [qualification]\n"
            "  - name: primary-probe\n    provider: mock\n    upstream_model: echo-primary\n"
            "    input_price_per_1m: 1\n    output_price_per_1m: 2\n"
            "    tier: medium\n    context_window: 8192\n    enabled: true\n"
            "    fallbacks: [qualification]\n"
            "  - name: restart-probe\n    provider: mock\n    upstream_model: slow\n"
            "    input_price_per_1m: 1\n    output_price_per_1m: 2\n"
            "    tier: small\n    context_window: 8192\n    enabled: true\n"
            "    deployments:\n      - id: restart\n        provider: mock\n"
            "        upstream_model: slow\n        mock: {latency_ms: 4500}\n",
            encoding="ascii",
        )
        env = dict(os.environ)
        env.update(
            GATEWAY_RUNTIME_ENV=str(env_file),
            GATEWAY_MODELS_FILE=str(models),
            PRODUCTION_POSTGRES_PASSWORD_FILE=str(password_file),
            PRODUCTION_POSTGRES_USER="gateway",
            PRODUCTION_POSTGRES_DB="gateway",
            PRODUCTION_MOCK_ENABLED="true",
            PRODUCTION_API_PORT=str(args.port),
        )
        interpolation = directory / "compose.env"
        interpolation.touch()
        docker = [
            "docker",
            "compose",
            "--env-file",
            str(interpolation),
            "-p",
            project,
            "-f",
            "compose.production.yml",
        ]

        def compose(*command: str) -> str:
            result = subprocess.run(
                [*docker, *command], cwd=ROOT, env=env, capture_output=True, text=True, timeout=480
            )
            if result.returncode:
                raise RuntimeError(f"Compose {command[0]} exited with {result.returncode}")
            return result.stdout.strip()

        def sql(statement: str, database: str = "gateway") -> str:
            return compose(
                "exec", "-T", "postgres", "psql", "-U", "gateway", "-d", database, "-Atc", statement
            )

        def recover(service: str, client: httpx.Client, path: str, status: int) -> float:
            started = time.monotonic()
            compose("start", service)
            wait_response(client, path, status)
            return round(time.monotonic() - started, 3)

        def wait_serving(request: Callable[[], httpx.Response]) -> tuple[float, list[int]]:
            started = time.monotonic()
            statuses = set()
            while time.monotonic() - started < 30:
                result = request()
                statuses.add(result.status_code)
                if result.status_code == 200:
                    return round(time.monotonic() - started, 3), sorted(statuses)
                if result.status_code != 503:
                    break
                time.sleep(0.1)
            raise RuntimeError(f"Completion did not recover. Observed statuses {sorted(statuses)}")

        def resources() -> dict[str, int]:
            output = compose(
                "exec",
                "-T",
                "api",
                "sh",
                "-ec",
                "ls /proc/1/fd | wc -l; "
                "sed -n 's/^VmRSS:[[:space:]]*\\([0-9]*\\).*/\\1/p' /proc/1/status",
            ).splitlines()
            return {"fds": int(output[0]), "rss_kib": int(output[1])}

        def redis(*command: str) -> str:
            return compose("exec", "-T", "redis", "redis-cli", *command)

        def admission_diagnostics() -> dict[str, object]:
            persistence = dict(
                line.split(":", 1)
                for line in redis("INFO", "persistence").splitlines()
                if ":" in line
            )
            metrics = compose(
                "exec",
                "-T",
                "api",
                "python",
                "-c",
                "import urllib.request; print(urllib.request.urlopen("
                "'http://127.0.0.1:9100/metrics', timeout=2).read().decode())",
            )
            return {
                "redis_latency_events": redis("--json", "LATENCY", "LATEST"),
                "redis_slowlog_length": int(redis("SLOWLOG", "LEN")),
                "redis_persistence": {
                    key: persistence[key]
                    for key in (
                        "rdb_bgsave_in_progress",
                        "aof_rewrite_in_progress",
                        "aof_pending_bio_fsync",
                        "aof_delayed_fsync",
                        "aof_last_write_status",
                    )
                },
                "api_metrics": [
                    line
                    for line in metrics.splitlines()
                    if not line.startswith("#")
                    and any(
                        name in line.split(" ", 1)[0]
                        for name in (
                            "redis_errors",
                            "redis_duration_seconds",
                            "event_loop_lag_seconds",
                        )
                    )
                ],
            }

        try:
            compose("up", "-d", "--wait", "postgres", "redis", "redis-cache")
            if args.admission_diagnostics:
                assert redis("CONFIG", "SET", "latency-monitor-threshold", "1") == "OK"
            compose("build", "api", "migrate")
            compose("run", "--rm", "-T", "migrate", "alembic", "upgrade", "0013")
            assert sql("select version_num from alembic_version") == "0013"
            compose("run", "--rm", "-T", "migrate")
            assert sql("select version_num from alembic_version") == "0014"
            checks["schema_chain"] = ["0013", "0014"]
            compose("up", "-d", "--wait", "api")
            compose(
                "run",
                "-d",
                "--no-deps",
                "--name",
                peer,
                "-p",
                f"127.0.0.1:{args.peer_port}:8000",
                "api",
            )
            with (
                httpx.Client(
                    base_url=f"http://127.0.0.1:{args.port}", timeout=10, trust_env=False
                ) as api,
                httpx.Client(
                    base_url=f"http://127.0.0.1:{args.peer_port}", timeout=10, trust_env=False
                ) as other,
            ):
                wait_response(other, "/readyz", 200)
                admin = {"Authorization": f"Bearer {token}"}
                tenant, tenant_auth = provision(api, admin, "qualification")
                limited, limited_auth = provision(api, admin, "concurrent")
                budgeted, budget_auth = provision(api, admin, "budgeted")
                tenant_count = 3

                def chat(
                    client: httpx.Client = api, auth: dict[str, str] = tenant_auth, **body: object
                ) -> httpx.Response:
                    return client.post("/v1/chat/completions", headers=auth, json={**CHAT, **body})

                assert api.get("/admin/tenants", headers=tenant_auth).status_code in (401, 403)
                result = api.put(
                    f"/admin/tenants/{limited}/rate-limits", headers=admin, json={"rpm_limit": 1}
                )
                assert result.status_code == 200, result.status_code
                diagnostics: dict[str, object] = {}
                if args.admission_diagnostics:
                    checks["admission_diagnostics"] = diagnostics
                    diagnostics["before_concurrent_admission"] = admission_diagnostics()
                with ThreadPoolExecutor(max_workers=2) as threads:
                    rate_replies = list(threads.map(lambda c: chat(c, limited_auth), (api, other)))
                replies = [reply.status_code for reply in rate_replies]
                checks["two_instance_rate_limit"] = sorted(replies)
                if args.admission_diagnostics:
                    diagnostics["after_concurrent_admission"] = admission_diagnostics()
                    diagnostics["concurrent_admission_replies"] = [
                        {
                            "status": reply.status_code,
                            "accounting_id": reply.headers.get("X-Gateway-Request-ID"),
                            "error_code": reply.json().get("error", {}).get("code"),
                        }
                        for reply in rate_replies
                    ]
                assert sorted(replies) == [200, 429], replies

                # The estimator reserves eight input and five output tokens. The mock
                # actually returns two input and four output tokens at prices one and two.
                # Existing spend plus reservations is the threshold. The first request
                # may overshoot it, including when both gateways attempt admission at once.
                result = api.put(
                    f"/admin/tenants/{budgeted}/budget",
                    headers=admin,
                    json={"monthly_budget": "0.00000500", "enforcement": "hard"},
                )
                assert result.status_code == 200, result.status_code
                with ThreadPoolExecutor(max_workers=2) as threads:
                    budget_replies = list(threads.map(lambda c: chat(c, budget_auth), (api, other)))
                budget_statuses = sorted(reply.status_code for reply in budget_replies)
                checks["two_instance_hard_budget"] = budget_statuses
                assert budget_statuses == [200, 429], budget_statuses
                refused = next(r for r in budget_replies if r.status_code == 429)
                assert refused.json()["error"]["code"] == "insufficient_quota"
                accounting_id = UUID(
                    next(r for r in budget_replies if r.is_success).headers["X-Gateway-Request-ID"]
                )
                if args.accounting:
                    token_tenant, token_auth = provision(api, admin, "token-limit")
                    isolated, isolated_auth = provision(api, admin, "cache-isolation")
                    tenant_count += 2
                    assert api.put(
                        f"/admin/tenants/{token_tenant}/rate-limits",
                        json={"tpm_limit": 13},
                        headers=admin,
                    ).is_success
                    with ThreadPoolExecutor(max_workers=2) as threads:
                        token_replies = list(
                            threads.map(lambda c: chat(c, token_auth), (api, other))
                        )
                    checks["two_instance_tpm"] = sorted(
                        reply.status_code for reply in token_replies
                    )
                    assert checks["two_instance_tpm"] == [200, 429], checks["two_instance_tpm"]
                    refused = next(r for r in token_replies if r.status_code == 429)
                    assert "tpm" in refused.json()["error"]["message"]
                    assert other.get("/admin/usage", headers=isolated_auth).status_code in (
                        401,
                        403,
                    )
                    assert api.patch(
                        f"/admin/tenants/{isolated}/cache", headers=admin, json={"mode": "exact"}
                    ).is_success

                def under_traffic(
                    name: str,
                    traffic_auth: dict[str, str],
                    *,
                    service: str | None = None,
                    mock_fault: str | None = None,
                    streaming: bool = False,
                ) -> None:
                    load = BackgroundTraffic(
                        str(api.base_url),
                        traffic_auth,
                        args.traffic_rps,
                        mock_fault,
                        streaming,
                    )
                    started = time.monotonic()
                    with ThreadPoolExecutor(max_workers=4) as pool:
                        futures = [pool.submit(load.worker, index) for index in range(4)]
                        try:
                            time.sleep(args.traffic_window)
                            load.phase = "during"
                            if service:
                                compose("stop", service)
                            time.sleep(args.traffic_window)
                            if service:
                                compose("start", service)
                                wait_response(api, "/readyz", 200)
                            load.phase = "after"
                            time.sleep(args.traffic_window)
                        finally:
                            load.stop.set()
                            for future in futures:
                                future.result()
                            scenarios.append(
                                {
                                    "scenario": name,
                                    "elapsed_seconds": time.monotonic() - started,
                                    "mock_fault": mock_fault,
                                    **load.results(),
                                }
                            )

                result = chat(model="fallback-probe")
                assert result.status_code == 200, result.status_code
                checks["mock_fallback"] = result.status_code
                for _ in range(10):
                    assert chat().status_code == 200
                checks["resources_warm"] = resources()
                for _ in range(args.requests):
                    assert chat().status_code == 200
                checks["resources_after"] = resources()
                checks["resource_requests"] = args.requests

                result = api.patch(
                    f"/admin/tenants/{tenant}/cache", headers=admin, json={"mode": "exact"}
                )
                assert result.status_code == 200, result.status_code

                def cache_hit(worker: httpx.Client = api) -> httpx.Response:
                    started = time.monotonic()
                    while time.monotonic() - started < 10:
                        candidate = chat(worker)
                        if candidate.headers.get("X-Gateway-Cache") == "hit-exact":
                            return candidate
                        time.sleep(0.1)
                    raise RuntimeError("Exact-cache hit did not appear")

                cache_hit()
                if args.accounting:
                    peer_hit = chat(other)
                    assert peer_hit.headers.get("X-Gateway-Cache") == "hit-exact", (
                        peer_hit.status_code
                    )
                    isolated_miss = chat(other, isolated_auth)
                    assert isolated_miss.headers.get("X-Gateway-Cache") == "miss"
                    checks["tenant_cache_isolation"] = {
                        "same_tenant_other_instance": peer_hit.headers["X-Gateway-Cache"],
                        "different_tenant_same_payload": isolated_miss.headers["X-Gateway-Cache"],
                        "tenant_key_denied_admin_usage": True,
                    }
                compose("stop", "redis-cache")
                result = chat()
                assert result.status_code == 200, result.status_code
                assert result.headers.get("X-Gateway-Cache") != "hit-exact"
                started = time.monotonic()
                compose("start", "redis-cache")
                cache_id = UUID(cache_hit().headers["X-Gateway-Request-ID"])
                scenarios.append(
                    {
                        "scenario": "cache Redis",
                        "outage_http": result.status_code,
                        "recovery_seconds": round(time.monotonic() - started, 3),
                    }
                )

                result = api.put(
                    f"/admin/tenants/{tenant}/budget",
                    headers=admin,
                    json={"monthly_budget": "1.00", "enforcement": "hard"},
                )
                assert result.status_code == 200, result.status_code
                assert chat().status_code == 200
                compose("stop", "redis")
                status = chat(model="fallback-probe").status_code
                assert status == 503, status
                assert api.get("/readyz").status_code == 503
                recovery = recover("redis", api, "/readyz", 200)
                serving, statuses = wait_serving(lambda: chat(model="fallback-probe"))
                scenarios.append(
                    {
                        "scenario": "admission Redis",
                        "outage_http": status,
                        "recovery_seconds": recovery,
                        "additional_seconds_until_completion": serving,
                        "completion_probe_statuses": statuses,
                    }
                )

                compose("stop", "postgres")
                status = api.get("/readyz").status_code
                assert status == 503, status
                recovery = recover("postgres", api, "/readyz", 200)
                serving, statuses = wait_serving(chat)
                scenarios.append(
                    {
                        "scenario": "PostgreSQL",
                        "outage_http": status,
                        "recovery_seconds": recovery,
                        "additional_seconds_until_completion": serving,
                        "completion_probe_statuses": statuses,
                    }
                )

                if args.accounting:
                    budget_path = f"/admin/tenants/{budgeted}/budget"
                    budget = other.get(budget_path, headers=admin).json()
                    assert budget["accounting_available"]
                    assert Decimal(budget["spend"]) == Decimal("0.00001000")
                    assert Decimal(budget["reserved"]) == 0
                    assert Decimal(budget["spend"]) > Decimal(budget["monthly_budget"])
                    usage = other.get("/admin/usage", headers=admin, params={"tenant_id": budgeted})
                    assert usage.status_code == 200
                    assert Decimal(usage.json()["data"][0]["total_cost"]) == Decimal(
                        budget["spend"]
                    )
                    checks["threshold_overshoot"] = {
                        name: budget[name] for name in ("spend", "reserved", "monthly_budget")
                    }
                    checks["threshold_overshoot"]["admin_usage_cost"] = usage.json()["data"][0][
                        "total_cost"
                    ]
                    compose("exec", "-T", "api", "python", "-m", "app.cli", "rollup")
                    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
                    params = {
                        "from": (hour - timedelta(hours=1)).isoformat(),
                        "to": (hour + timedelta(hours=1)).isoformat(),
                        "tenant_id": tenant,
                    }
                    savings = other.get("/admin/savings", params=params, headers=admin)
                    assert savings.status_code == 200
                    values = savings.json()["metrics"]
                    ledger = sql(
                        "select count(*), sum(cost), sum(baseline_cost), "
                        "sum(saved_cost) filter "
                        "(where cache_status in ('hit_exact','hit_semantic')) "
                        f"from request_logs where tenant_id = '{UUID(tenant)}' "
                        f"and created_at >= '{params['from']}' and created_at < '{params['to']}'"
                    ).split("|")
                    assert values["requests"] == int(ledger[0])
                    assert Decimal(values["cost"]) == Decimal(ledger[1])
                    assert Decimal(values["baseline_cost"]) == Decimal(ledger[2])
                    assert Decimal(values["cache_saved_cost"]) == Decimal(ledger[3])
                    assert Decimal(values["total_savings"]) == Decimal(ledger[2]) - Decimal(
                        ledger[1]
                    )
                    assert Decimal(values["routing_cascade_savings"]) == (
                        Decimal(values["total_savings"]) - Decimal(ledger[3])
                    )
                    checks["dashboard_reconciliation"] = values

                if args.traffic_rps:
                    load_id, traffic_auth = provision(api, admin, "sustained-traffic")
                    tenant_count += 1
                    response = api.put(
                        f"/admin/tenants/{load_id}/budget",
                        headers=admin,
                        json={"monthly_budget": "1000", "enforcement": "hard"},
                    )
                    assert response.status_code == 200, response.status_code
                    for service in ("redis-cache", "redis", "postgres"):
                        under_traffic(
                            service + " with paced traffic", traffic_auth, service=service
                        )
                    under_traffic("primary mock outage", traffic_auth, mock_fault="unavailable")
                    under_traffic(
                        "primary mock rate limiting", traffic_auth, mock_fault="rate_limit"
                    )
                    under_traffic(
                        "slow first stream chunk",
                        traffic_auth,
                        mock_fault="slow_first_1500",
                        streaming=True,
                    )

                if args.failure_checks:
                    restart_tenant, restart_auth = provision(api, admin, "restart-probe")
                    tenant_count += 1
                    budget_path = f"/admin/tenants/{restart_tenant}/budget"
                    assert api.put(
                        budget_path,
                        headers=admin,
                        json={"monthly_budget": "1", "enforcement": "hard"},
                    ).is_success
                    with ThreadPoolExecutor(max_workers=1) as threads:
                        request = threads.submit(chat, api, restart_auth, model="restart-probe")
                        started = time.monotonic()
                        while time.monotonic() - started < 4:
                            snapshot = other.get(budget_path, headers=admin).json()
                            if Decimal(snapshot["reserved"]) > 0:
                                break
                            time.sleep(0.025)
                        else:
                            raise RuntimeError("No observable in-flight admission before restart")
                        assert not request.done()
                        started = time.monotonic()
                        compose("restart", "api")
                        wait_response(api, "/readyz", 200)
                        response = request.result()
                        assert (
                            response.status_code == 200
                            and response.json()["usage"]["total_tokens"] == 6
                        )
                        scenarios.append(
                            {
                                "scenario": "API graceful restart during non-stream completion",
                                "in_flight_http": response.status_code,
                                "recovery_seconds": round(time.monotonic() - started, 3),
                                "accounting_id": response.headers["X-Gateway-Request-ID"],
                            }
                        )

                    with api.stream(
                        "POST",
                        "/v1/chat/completions",
                        json={**CHAT, "stream": True},
                        headers={**restart_auth, "X-Mock-Failure": "stall_2_4500"},
                    ) as stream:
                        assert stream.status_code == 200
                        lines = stream.iter_lines()
                        for line in lines:
                            if line.startswith("data: {") and any(
                                choice.get("delta", {}).get("content")
                                for choice in json.loads(line[6:]).get("choices", [])
                            ):
                                break
                        else:
                            raise RuntimeError("No stream content before restart")
                        started = time.monotonic()
                        restart = subprocess.Popen(
                            [*docker, "restart", "api"],
                            cwd=ROOT,
                            env=env,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        try:
                            assert "data: [DONE]" in list(lines)
                        finally:
                            assert restart.wait(timeout=45) == 0
                        wait_response(api, "/readyz", 200)
                        scenarios.append(
                            {
                                "scenario": "API graceful restart during active stream",
                                "stream_received_done": True,
                                "recovery_seconds": round(time.monotonic() - started, 3),
                                "accounting_id": stream.headers["X-Gateway-Request-ID"],
                            }
                        )

                    cache_hit(other)
                    for service in ("redis", "redis-cache"):
                        assert (
                            compose(
                                "exec",
                                "-T",
                                service,
                                "redis-cli",
                                "ACL",
                                "SETUSER",
                                "default",
                                "-publish",
                            )
                            == "OK"
                        )
                    try:
                        started = time.monotonic()
                        response = api.post(
                            "/admin/cache/invalidate",
                            headers=admin,
                            json={
                                "scope": "tenant",
                                "tenant_id": tenant,
                                "reason": "closeout pubsub test",
                            },
                        )
                        assert response.status_code == 200, response.status_code
                        while time.monotonic() - started < 5.25:
                            response = chat(other)
                            assert response.status_code == 200
                            if response.headers.get("X-Gateway-Cache") != "hit-exact":
                                break
                            time.sleep(0.05)
                        else:
                            raise RuntimeError("Cache generation did not refresh within its window")
                        generation_seconds = round(time.monotonic() - started, 3)

                        assert other.get("/v1/models", headers=restart_auth).status_code == 200
                        keys = api.get(f"/admin/tenants/{restart_tenant}/keys", headers=admin)
                        key_id = UUID(keys.json()["data"][0]["id"])
                        started = time.monotonic()
                        assert api.post(f"/admin/keys/{key_id}/revoke", headers=admin).is_success
                        auth_reply = other.get("/v1/models", headers=restart_auth)
                        stale = auth_reply.status_code == 200
                        while auth_reply.status_code == 200 and time.monotonic() - started < 10.25:
                            time.sleep(0.05)
                            auth_reply = other.get("/v1/models", headers=restart_auth)
                        assert auth_reply.status_code in (401, 403)
                        scenarios.append(
                            {
                                "scenario": "Redis pub/sub publications denied",
                                "cache_miss_after_seconds": generation_seconds,
                                "peer_auth_initially_stale": stale,
                                "peer_revocation_http": auth_reply.status_code,
                                "peer_revocation_after_seconds": round(
                                    time.monotonic() - started, 3
                                ),
                            }
                        )
                    finally:
                        for service in ("redis", "redis-cache"):
                            assert (
                                compose(
                                    "exec",
                                    "-T",
                                    service,
                                    "redis-cli",
                                    "ACL",
                                    "SETUSER",
                                    "default",
                                    "+publish",
                                )
                                == "OK"
                            )

            compose("stop", "api")
            for scenario in scenarios:
                if scenario.get("accounting_id"):
                    request_uuid = UUID(str(scenario["accounting_id"]))
                    observed = sql(f"select status from request_logs where id = '{request_uuid}'")
                    assert observed == "success"
                    scenario["persisted_request"] = observed
            assert sql("select count(*) from tenants") == str(tenant_count)
            for label, identity, expected in (
                ("ordinary", accounting_id, "2|4|0.00001000||0.00001000"),
                ("exact_hit", cache_id, "0|0|0.00000000|0.00001000|0.00001000"),
            ):
                row = sql(
                    "select prompt_tokens, completion_tokens, cost, saved_cost, baseline_cost "
                    f"from request_logs where id = '{identity}'"
                )
                assert row == expected, (label, row)
                checks.setdefault("accounting", {})[label] = row.split("|")
            compose(
                "exec",
                "-T",
                "postgres",
                "pg_dump",
                "-U",
                "gateway",
                "-Fc",
                "-f",
                "/tmp/qualification.dump",
                "gateway",
            )
            compose("exec", "-T", "postgres", "createdb", "-U", "gateway", "qualification_restore")
            compose(
                "exec",
                "-T",
                "postgres",
                "pg_restore",
                "--exit-on-error",
                "-U",
                "gateway",
                "-d",
                "qualification_restore",
                "/tmp/qualification.dump",
            )
            for table in (
                "tenants",
                "api_keys",
                "request_logs",
                "request_attempts",
                "alembic_version",
            ):
                original = sql(f"select count(*) from {table}")
                assert original == sql(f"select count(*) from {table}", "qualification_restore")
                checks.setdefault("restored_counts", {})[table] = int(original)
        finally:
            args.output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
            subprocess.run(
                ["docker", "rm", "-f", peer], capture_output=True, timeout=30, check=False
            )
            compose("down", "-v", "--remove-orphans")


if __name__ == "__main__":
    main()
