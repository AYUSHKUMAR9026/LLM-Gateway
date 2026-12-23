"""Sample cleanup after one bounded mock-only workload on disposable dependencies."""

import argparse
import asyncio
import json
import secrets
from collections import Counter
from pathlib import Path
from uuid import uuid4

import httpx
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app
from scripts.performance_http import ADMISSION_REDIS, CACHE_REDIS, MODES, PATH, serve, setup
from scripts.performance_load import resource_sample
from scripts.qualify_hardening import CHAT


async def probe() -> dict[str, object]:
    settings = Settings(
        app_env="test",
        admin_token=SecretStr(secrets.token_urlsafe(32)),
        key_hash_secret=SecretStr(secrets.token_urlsafe(32)),
        redis_fail_open=False,
        mock_enabled=True,
        cache_embedder="fake",
        redis_prefix="resource_" + uuid4().hex,
        cache_redis_prefix="resource_" + uuid4().hex,
        openai_api_key=None,
        groq_api_key=None,
        gemini_api_key=None,
        metrics_enabled=False,
    )
    if (
        settings.redis_url.get_secret_value() != ADMISSION_REDIS
        or settings.cache_redis_url.get_secret_value() != CACHE_REDIS
        or not settings.database_url.get_secret_value().endswith("@postgres:5432/gateway_resource")
    ):
        raise RuntimeError("Resource sampling requires the disposable Compose Redis endpoints")
    app = create_app(settings)
    samples: dict[str, object] = {}
    observations: dict[str, Counter[str]] = {}
    outcomes = (
        "exact",
        "exact",
        "miss",
        "miss",
        "stream",
        "disconnect",
        "provider_failure",
        "retry",
        "fallback",
        "failed_stream",
    )
    async with serve(app) as url:
        async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
            (await client.get("/readyz")).raise_for_status()
            tenants, keys = await setup(app, client, MODES["exact"], ("a", "b"))
            deployments = app.state.gateway.health

            async def sample(stage: str) -> dict[str, object]:
                data = await resource_sample(app, tenants)
                data["active_deployment_slots"] = {
                    key: (await deployments.snapshot(key))["in_flight"]
                    for key in app.state.gateway.available
                }
                data["active_batch_tasks"] = len(app.state.redis.batcher.tasks)
                data["pending_batch_commands"] = len(app.state.redis.batcher.pending)
                data["quality_queue"] = app.state.usage_logger.quality.queue.qsize()
                data["redis_errors"] = dict(app.state.redis.counters)
                samples[stage] = data
                return data

            async def request(index: int, scenario: str) -> str:
                key = keys["ab"[(index // len(outcomes)) % 2]]
                body = {
                    **CHAT,
                    "model": "mock-echo",
                    "messages": [
                        {
                            "role": "user",
                            "content": "closeout cache seed"
                            if scenario == "exact"
                            else f"closeout item {index}",
                        }
                    ],
                }
                if scenario in {"stream", "disconnect", "failed_stream"}:
                    fault = {"disconnect": "stall_2_250", "failed_stream": "malformed_stream"}
                    headers = {
                        **key,
                        **({"X-Mock-Failure": fault[scenario]} if scenario in fault else {}),
                    }
                    async with client.stream(
                        "POST", PATH, json={**body, "stream": True}, headers=headers
                    ) as response:
                        if response.status_code != 200:
                            return str(response.status_code)
                        async for line in response.aiter_lines():
                            if (
                                scenario == "disconnect"
                                and line.startswith("data: {")
                                and any(
                                    choice.get("delta", {}).get("content")
                                    for choice in json.loads(line[6:]).get("choices", [])
                                )
                            ):
                                return "client_closed_after_content"
                            if line == "data: [DONE]":
                                return "done"
                            if '"error"' in line:
                                return "stream_error"
                    return "stream_incomplete"

                headers = dict(key)
                if scenario == "fallback":
                    body["model"] = "mock-primary:unavailable"
                if scenario == "retry":
                    body["model"] = "mock-echo:unavailable_then_success_1"
                if scenario == "provider_failure":
                    headers["X-Mock-Failure"] = "bad_request"
                response = await client.post(PATH, json=body, headers=headers)
                cache_status = response.headers.get("X-Gateway-Cache", "-")
                attempts = response.headers.get("X-Gateway-Attempts", "0")
                fallback = response.headers.get("X-Gateway-Fallback-Used", "false")
                return (
                    f"{response.status_code} {cache_status} attempts={attempts} fallback={fallback}"
                )

            async def workload(count: int, stage: str) -> None:
                for start in range(0, count, 8):
                    indexes = range(start, min(start + 8, count))
                    replies = await asyncio.gather(
                        *(request(index, outcomes[index % len(outcomes)]) for index in indexes)
                    )
                    for index, reply in zip(indexes, replies, strict=True):
                        label = outcomes[index % len(outcomes)]
                        observations.setdefault(f"{stage}/{label}", Counter())[reply] += 1

            await sample("before")
            await workload(40, "warmup")
            await app.state.cache.flush()
            await app.state.usage_logger.flush()
            await sample("after_warmup")
            await workload(1000, "mixed")
            await sample("after_workload")
        await asyncio.sleep(12)
        final = await sample("after_client_close_and_12s_cleanup")
        if final["active_budget_reservations"]:
            await asyncio.sleep(settings.reservation_ttl_seconds)
            await sample("after_reservation_expiry")
    return {"outcomes": observations, "samples": samples}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = asyncio.run(probe())
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
