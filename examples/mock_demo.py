"""Run the mock demo with the OpenAI Python SDK. See examples/README.md."""

import argparse
import os
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import httpx
from openai import OpenAI

PROMPT = "6 * 7"


def client(url: str, key: str) -> OpenAI:
    return OpenAI(base_url=url, api_key=key, max_retries=0, timeout=15)


def complete(gateway: OpenAI, model: str, prompt: str) -> tuple[str, httpx.Headers]:
    raw = gateway.chat.completions.with_raw_response.create(
        model=model, messages=[{"role": "user", "content": prompt}], temperature=0
    )
    answer = raw.parse().choices[0].message.content or ""
    return answer, raw.headers


def require(ok: bool, message: str) -> None:
    if not ok:
        raise SystemExit(message)


def basic(gateway: OpenAI, prompt: str) -> None:
    answer, headers = complete(gateway, "mock-echo", prompt)
    require(
        prompt in answer and headers.get("X-Gateway-Provider") == "mock",
        "Mock chat failed",
    )
    print("PASS basic chat")


def streaming(gateway: OpenAI, prompt: str) -> None:
    with gateway.chat.completions.create(
        model="mock-echo", messages=[{"role": "user", "content": prompt}], stream=True
    ) as stream:
        answer = "".join(
            chunk.choices[0].delta.content or "" for chunk in stream if chunk.choices
        )
    require(prompt in answer, "Mock stream failed")
    print("PASS streaming")


def exact_cache(gateway: OpenAI, prompt: str) -> None:
    _, first = complete(gateway, "mock-echo", prompt)
    require(
        first.get("X-Gateway-Cache") == "miss",
        "Expected first request to miss exact cache",
    )
    end = monotonic() + 5
    while monotonic() < end:
        _, later = complete(gateway, "mock-echo", prompt)
        if later.get("X-Gateway-Cache") == "hit-exact":
            print("PASS exact cache miss then hit")
            return
        sleep(0.1)
    raise SystemExit("Exact cache fill was not observed")


def invalidate(gateway: OpenAI, prompt: str) -> None:
    gateway.post("/cache/invalidate", body={"scope": "tenant"}, cast_to=dict[str, Any])
    _, after = complete(gateway, "mock-echo", prompt)
    require(
        after.get("X-Gateway-Cache") == "miss",
        "Expected cache miss after generation bump",
    )
    print("PASS cache generation invalidation")


def routing(admin: OpenAI, gateway: OpenAI, tenant_id: str) -> None:
    admin.patch(
        f"/admin/tenants/{tenant_id}/cache",
        body={"mode": "off"},
        cast_to=dict[str, Any],
    )
    admin.patch(
        f"/admin/tenants/{tenant_id}/routing",
        body={"mode": "on", "engine": "rules", "policy": "balanced"},
        cast_to=dict[str, Any],
    )
    _, headers = complete(gateway, "auto", PROMPT)
    require(
        headers.get("X-Gateway-Route-Model") == "demo-small", "Rules route mismatch"
    )
    _, headers = complete(gateway, "demo-fallback", PROMPT)
    require(headers.get("X-Gateway-Model") == "demo-small", "Mock fallback mismatch")
    admin.patch(
        f"/admin/tenants/{tenant_id}/quality",
        body={"cascade_mode": "on", "cascade_max_escalations": 2},
        cast_to=dict[str, Any],
    )
    answer, headers = complete(gateway, "auto", PROMPT)
    require(
        answer == "42" and headers.get("X-Gateway-Route-Model") == "demo-powerful",
        "Mock cascade did not reach the powerful tier",
    )
    print("PASS rules routing, provider fallback and deterministic cascade")


def run(action: str) -> None:
    url = os.environ.get("GATEWAY_URL", "http://localhost:8000").rstrip("/")
    prompt = f"Hello mock gateway {uuid4().hex}"
    if action in {"basic", "streaming"} and (
        key := os.environ.get("GATEWAY_TENANT_KEY")
    ):
        with client(f"{url}/v1", key) as gateway:
            (basic if action == "basic" else streaming)(gateway, prompt)
        return
    if action == "smoke":
        dashboard = os.environ.get("DASHBOARD_URL", "http://localhost:3100").rstrip("/")
        for endpoint in (f"{url}/healthz", f"{url}/readyz", f"{dashboard}/api/health"):
            httpx.get(endpoint, timeout=10).raise_for_status()
        print("PASS API and dashboard health")
    with client(url, os.environ["GATEWAY_ADMIN_TOKEN"]) as admin:
        system = admin.get("/admin/system", cast_to=dict[str, Any])
        require(
            isinstance(system.get("version"), str), "Admin system version was missing"
        )
        if action == "admin":
            print("PASS admin system status")
            return
        slug = f"mock-example-{uuid4().hex[:12]}"
        tenant = admin.post(
            "/admin/tenants",
            body={"name": "Mock client example", "slug": slug},
            cast_to=dict[str, Any],
        )
        tenant_path = f"/admin/tenants/{tenant['id']}"
        key_data = admin.post(
            f"{tenant_path}/keys",
            body={"name": "Disposable example"},
            cast_to=dict[str, Any],
        )
        try:
            if action in {"cache", "invalidate", "smoke"}:
                admin.patch(
                    f"{tenant_path}/cache",
                    body={"mode": "exact"},
                    cast_to=dict[str, Any],
                )
            with client(f"{url}/v1", key_data["key"]) as gateway:
                names = {model.id for model in gateway.models.list()}
                require("demo-powerful" in names, "Use the mock demo Compose overlay")
                if action in {"basic", "smoke"}:
                    basic(gateway, prompt)
                if action in {"streaming", "smoke"}:
                    streaming(gateway, prompt)
                if action in {"cache", "invalidate", "smoke"}:
                    exact_cache(gateway, f"{prompt} exact-cache")
                if action in {"invalidate", "smoke"}:
                    invalidate(gateway, f"{prompt} exact-cache")
                if action in {"routing", "smoke"}:
                    routing(admin, gateway, tenant["id"])
        finally:
            admin.post(f"/admin/keys/{key_data['id']}/revoke", cast_to=dict[str, Any])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "basic",
            "streaming",
            "cache",
            "routing",
            "invalidate",
            "admin",
            "smoke",
        ),
    )
    try:
        run(parser.parse_args().action)
    except Exception as exc:  # noqa: BLE001 - report exception type without credentials
        raise SystemExit(f"Mock example failed ({type(exc).__name__})") from None


if __name__ == "__main__":
    main()
