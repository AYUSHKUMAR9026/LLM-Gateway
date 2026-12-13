"""Verify the Compose target, catalog exposure and provisioned Grafana objects."""

import asyncio
import json
import os
import subprocess
from pathlib import Path

import httpx

DASHBOARDS = Path(__file__).resolve().parents[2] / "observability/grafana/dashboards"


async def main() -> None:
    seeded = await asyncio.to_thread(
        subprocess.run,
        ["docker", "compose", "exec", "-T", "api", "python", "-m", "app.cli", "seed"],
        capture_output=True,
        text=True,
        check=True,
    )
    key = json.loads(seeded.stdout)["key"]
    async with httpx.AsyncClient(timeout=10) as client:
        for _ in range(3):
            response = await client.post(
                "http://127.0.0.1:8000/v1/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={"model": "mock-echo", "messages": [{"role": "user", "content": "smoke"}]},
            )
            response.raise_for_status()
        for _ in range(30):
            targets = (await client.get("http://127.0.0.1:9090/api/v1/targets")).json()
            if any(
                t["labels"]["job"] == "llmgw" and t["health"] == "up"
                for t in targets["data"]["activeTargets"]
            ):
                break
            await asyncio.sleep(1)
        else:
            raise RuntimeError("Prometheus API target did not become healthy")
        for metric in (
            "llmgw_build_info",
            "llmgw_http_requests_total",
            "llmgw_stage_duration_seconds_count",
        ):
            result = await client.get(
                "http://127.0.0.1:9090/api/v1/query", params={"query": metric}
            )
            assert result.json()["data"]["result"], metric
        auth = ("admin", os.environ["GRAFANA_ADMIN_PASSWORD"])
        health = await client.get("http://127.0.0.1:3000/api/health")
        health.raise_for_status()
        sources = await client.get("http://127.0.0.1:3000/api/datasources", auth=auth)
        assert any(s["type"] == "prometheus" for s in sources.json())
        dashboards = await client.get("http://127.0.0.1:3000/api/search", auth=auth)
        assert len([d for d in dashboards.json() if d["type"] == "dash-db"]) >= 6
        for path in DASHBOARDS.glob("*.json"):
            dashboard = json.loads(path.read_text())
            for panel in dashboard["panels"]:
                for target in panel.get("targets", []):
                    expression = target["expr"]
                    for variable in ("model", "provider", "tenant"):
                        expression = expression.replace("$" + variable, ".*")
                    parsed = await client.get(
                        "http://127.0.0.1:9090/api/v1/query", params={"query": expression}
                    )
                    assert parsed.json()["status"] == "success", (path, expression, parsed.text)
        print("Prometheus target up; catalog present; Grafana healthy; six dashboards provisioned")


if __name__ == "__main__":
    asyncio.run(main())
