"""Run bounded mock-only probes against a disposable production Compose project."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
CHAT = {
    "model": "qualification",
    "max_tokens": 5,
    "temperature": 0,
    "messages": [{"role": "user", "content": "one two"}],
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
    args = parser.parse_args()
    if args.redis_timeout is not None and not 0 < args.redis_timeout <= 1:
        parser.error("--redis-timeout must be greater than zero and at most one second")
    project = "hardening-" + uuid4().hex[:10]
    peer = project + "-peer"
    checks: dict[str, Any] = {}
    scenarios: list[dict[str, object]] = []
    evidence = {
        "redis_timeout_override_seconds": args.redis_timeout,
        "checks": checks,
        "failure_scenarios": scenarios,
    }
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
            "    fallbacks: [qualification]\n",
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

        try:
            compose("up", "-d", "--wait", "postgres", "redis", "redis-cache")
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

                def chat(
                    client: httpx.Client = api, auth: dict[str, str] = tenant_auth, **body: object
                ) -> httpx.Response:
                    return client.post("/v1/chat/completions", headers=auth, json={**CHAT, **body})

                assert api.get("/admin/tenants", headers=tenant_auth).status_code in (401, 403)
                result = api.put(
                    f"/admin/tenants/{limited}/rate-limits", headers=admin, json={"rpm_limit": 1}
                )
                assert result.status_code == 200, result.status_code
                with ThreadPoolExecutor(max_workers=2) as threads:
                    replies = list(
                        threads.map(lambda c: chat(c, limited_auth).status_code, (api, other))
                    )
                checks["two_instance_rate_limit"] = sorted(replies)
                assert sorted(replies) == [200, 429], replies

                # The estimator reserves eight input and five output tokens. The mock
                # actually returns two input and four output tokens at prices one and two.
                # The documented threshold applies to existing spend plus reservations.
                # Either the first reservation or its settled cost blocks the second request.
                result = api.put(
                    f"/admin/tenants/{budgeted}/budget",
                    headers=admin,
                    json={"monthly_budget": "0.00001000", "enforcement": "hard"},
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

                def cache_hit() -> httpx.Response:
                    started = time.monotonic()
                    while time.monotonic() - started < 10:
                        candidate = chat()
                        if candidate.headers.get("X-Gateway-Cache") == "hit-exact":
                            return candidate
                        time.sleep(0.1)
                    raise RuntimeError("Exact-cache hit did not appear")

                cache_hit()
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

            compose("stop", "api")
            assert sql("select count(*) from tenants") == "3"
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
