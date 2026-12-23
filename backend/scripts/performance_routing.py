"""Measure isolated routing decisions using the committed artifact and synthetic corpus."""

import argparse
import hashlib
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from app.core.auth import AuthContext
from app.core.errors import GatewayError
from app.eval.build_routing_corpus import build
from app.registry.models import ModelRegistry
from app.routing.features import TIERS, Features, extract
from app.routing.router import Router
from app.schemas.chat import ChatRequest
from scripts.performance import REPORTS, evidence, percentiles, write_json


def run(decisions: int) -> dict[str, Any]:
    report = evidence(
        "routing-isolated",
        "microbenchmark",
        {
            "decisions_per_mode": decisions,
            "corpus": "built-in synthetic routing corpus",
            "warmup_per_mode": 1000,
        },
    )
    registry = ModelRegistry.model_validate(
        {
            "models": [
                {
                    "name": tier,
                    "provider": "mock",
                    "upstream_model": tier,
                    "tier": tier,
                    "context_window": 32000,
                    "enabled": True,
                    "supports_json_mode": tier != "small",
                    "supports_tools": tier != "small",
                    "input_price_per_1m": 1,
                    "output_price_per_1m": 2,
                }
                for tier in TIERS
            ]
        }
    )
    router = Router(registry)
    if router.artifact is None:
        raise RuntimeError("Expected the committed routing artifact to load")
    artifact = router.artifact
    artifact_file = Path(__file__).resolve().parents[1] / "app/routing/data/ml_artifact.json"
    report["artifact"] = {
        "sha256": hashlib.sha256(artifact_file.read_bytes()).hexdigest(),
        "provenance": artifact.provenance,
        "router_version": artifact.router_version,
    }
    requests = [ChatRequest(model="auto", messages=row.messages, max_tokens=256) for row in build()]
    context = AuthContext(UUID(int=0), "perf", UUID(int=0), None)
    ml = replace(context, routing_engine="ml")
    metrics = {}
    for mode, ctx in (("rules", context), ("ml", ml)):
        for i in range(1000):
            router.decide(requests[i % len(requests)], ctx)
        elapsed, tiers, engines = [], Counter[str](), Counter[str]()
        for i in range(decisions):
            request = requests[i % len(requests)]
            before = time.perf_counter_ns()
            decision = router.decide(request, ctx)
            elapsed.append((time.perf_counter_ns() - before) / 1000)
            tiers[decision.routed_tier] += 1
            engines[decision.engine] += 1
        metrics[mode] = {
            "latency_us": percentiles(elapsed),
            "tiers": dict(tiers),
            "engines": dict(engines),
        }
    features = [extract(item) for item in requests]
    metrics["feature_extraction"] = {"latency_us": measure(extract, requests, decisions)}
    metrics["ml_inference_with_sparse_conversion"] = {
        "latency_us": measure(artifact.predict, features, decisions)
    }
    report["measurements"] = metrics
    with TemporaryDirectory(prefix="perf-routing-") as folder:
        broken = Path(folder) / "incompatible.json"
        broken.write_text(
            artifact.model_copy(update={"feature_version": "incompatible"}).model_dump_json()
        )
        fallback = Router(registry, broken).decide(requests[0], ml)
    restricted = replace(context, allowed_models=("powerful",))
    allowed = all(
        router.decide(request, restricted).routed_model == "powerful" for request in requests
    )
    blocked = replace(context, allowed_models=("small",))
    structured = requests[0].model_copy(update={"response_format": {"type": "json_object"}})
    capability = False
    try:
        router.decide(structured, blocked)
    except GatewayError as exc:
        capability = exc.code == "routing_capability_missing"
    report["checks"] = {
        "allowed_model_only": allowed,
        "structured_capability_rejected": capability,
        "incompatible_artifact_uses_rules": fallback.engine == "rules"
        and "ml_fallback_rules" in fallback.reason_codes,
    }
    return report


def measure(
    fn: Callable[[Any], Any],
    items: list[ChatRequest] | list[Features],
    count: int,
) -> dict[str, float] | None:
    values = []
    for i in range(count):
        before = time.perf_counter_ns()
        fn(items[i % len(items)])
        values.append((time.perf_counter_ns() - before) / 1000)
    return percentiles(values)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--decisions", default=10000, type=int, choices=range(10000, 100001), metavar="N"
    )
    parser.add_argument("--output", type=Path, default=REPORTS / "routing-isolated.json")
    args = parser.parse_args()
    write_json(args.output, run(args.decisions))


if __name__ == "__main__":
    main()
