import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from test_routing import chat, context, registry

from app.eval.build_routing_corpus import CATEGORIES, build
from app.eval.build_routing_corpus import main as corpus_main
from app.eval.collect_routing_data import Collector, Pacer, append, read_jsonl
from app.eval.routing_dataset import Prompt, dataset_hash, labels, load, split_groups, subset
from app.eval.routing_metrics import metrics, observations, wilson
from app.eval.verifiers import verify
from app.routing.features import CONFIG, TIERS, extract, feature_signature
from app.routing.ml import LinearModel, MLArtifact, sigmoid
from app.routing.router import Router


def artifact() -> MLArtifact:
    return MLArtifact(
        router_version="fixture-v2",
        feature_version=CONFIG.feature_version,
        feature_signature=feature_signature(),
        hashing_dimension=CONFIG.hashing_dimension,
        tiers=list(TIERS),
        models={
            t: LinearModel(weights={}, intercept=36 if t == "powerful" else -36) for t in TIERS
        },
        thresholds=dict(CONFIG.ml_thresholds),
        dataset_hash="fixture-only",
        trained_at="2026-12-11",
        provenance="synthetic fixture; not real trained weights",
    )


def answer(record: Prompt) -> str:
    spec = record.verifier
    if spec["type"] == "json":
        return json.dumps(spec["fields"])
    if spec["type"] == "constraints":
        return json.dumps([f"planet{i}" for i in range(spec["count"])])
    return str(spec["expected"])


def fixture_rows(records: list[Prompt]) -> list[dict[str, Any]]:
    return [
        {
            "prompt_id": r.id,
            "tier": t,
            "model": t,
            "http_status": 200,
            "text": answer(r) if i >= min((r.difficulty - 1) // 2, 2) else "wrong",
            "notional_cost": str(i + 1),
        }
        for r in records
        for i, t in enumerate(TIERS)
    ]


def test_corpus_determinism_verifiability_splits(tmp_path: Path) -> None:
    records = build()
    assert len(records) == 640 and build() == records
    assert len({r.id for r in records}) == 640
    assert all(sum(r.category == cat for r in records) >= 60 for cat in CATEGORIES)
    assert all(verify(answer(r), r.verifier).passed for r in records)
    splits = split_groups(records)
    assert [
        sum(splits[r.group_id] == split for r in records) for split in ("train", "dev", "test")
    ] == [320, 128, 192]
    with pytest.raises(ValueError, match="TEST"):
        subset(records, "test", training=True)
    assert all(
        r.category != "logic" for r in subset(records, "train", training=True, leave_out="logic")
    )
    assert dataset_hash(records) == dataset_hash(list(reversed(records)))
    with pytest.raises(ValueError):
        build(per_category=61)
    out = tmp_path / "corpus.jsonl"
    with patch.object(sys, "argv", ["corpus", "--out", str(out)]):
        corpus_main()
    assert load(out) == records
    out.write_text(records[0].model_dump_json() + "\n" + records[0].model_dump_json())
    with pytest.raises(ValueError, match="Duplicate"):
        load(out)


@pytest.mark.parametrize(
    "text,spec,passed",
    [
        (" A  B ", {"type": "exact", "expected": "a b"}, True),
        ("a", {"type": "exact", "expected": "b"}, False),
        ("1.001", {"type": "numeric", "expected": 1, "tolerance": 0.01}, True),
        ("nan", {"type": "numeric", "expected": 1}, False),
        ("oops", {"type": "numeric", "expected": 1}, False),
        ("Answer: (B)", {"type": "choice", "expected": "B"}, True),
        ("A or B", {"type": "choice", "expected": "B"}, False),
        ('{"a":2}', {"type": "json", "fields": {"a": 2}, "exact_fields": True}, True),
        ('{"a":2,"b":3}', {"type": "json", "fields": {"a": 2}, "exact_fields": True}, False),
        ("bad json", {"type": "json", "fields": {}}, False),
        ("abc", {"type": "regex", "pattern": "[a-z]+"}, True),
        ("x", {"type": "unsupported"}, False),
        ('["planet"]', {"type": "constraints", "count": 1, "keywords": ["planet"]}, True),
        ("word", {"type": "constraints", "max_words": 0}, False),
    ],
)
def test_verifiers(text: str, spec: dict[str, Any], passed: bool) -> None:
    assert verify(text, spec).passed == passed
    assert asdict(verify(text, spec))["strength"] in ("strong", "weak")


async def test_pacing(tmp_path: Path) -> None:
    elapsed = 0.0

    async def sleep(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    pacer = Pacer(60, 600, sleep, lambda: elapsed)
    await pacer.acquire(100)
    await pacer.acquire(100)
    assert elapsed == 10
    with pytest.raises(ValueError):
        await pacer.acquire(1000)
    with pytest.raises(ValueError):
        Pacer(0, 100)


async def test_collection_backoff_resume_caps(tmp_path: Path) -> None:
    records = build()[:2]
    attempts = 0
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.headers["X-Gateway-Cache-Control"] == "bypass"
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(
            200,
            json={
                "model": "small",
                "choices": [{"message": {"content": answer(records[0])}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
            headers={"X-Request-ID": "fixture-request"},
        )

    out = tmp_path / "results.jsonl"
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://gateway"
    ) as client:
        collector = Collector(
            client,
            registry(),
            {"small": "small"},
            out,
            key="secret-never-write",
            max_calls=2,
            daily_cap=3,
            rpm=600000,
            tpm=60000000,
            sleep=sleep,
        )
        assert collector.dry_run(records)["batch_calls"] == 2
        assert (await collector.run(records))["calls"] == 2
        assert waits and max(waits) >= 2
        resumed = Collector(
            client,
            registry(),
            {"small": "small"},
            out,
            key="secret",
            max_calls=5,
            daily_cap=3,
            rpm=600000,
            tpm=60000000,
            sleep=sleep,
        )
        assert len(resumed.pending(records)) == 1
        assert (await resumed.run(records))["calls"] == 1
    text = out.read_text()
    assert "secret" not in text and "Authorization" not in text
    assert read_jsonl(out)[-1]["gateway_request_id"] == "fixture-request"
    with out.open("a") as file:
        file.write('{"interrupted"')
    assert len(read_jsonl(out)) == 3
    append(out, {"repaired": True})
    assert read_jsonl(out)[-1] == {"repaired": True}


def test_labels_metrics_and_ml_validation(tmp_path: Path) -> None:
    records = build()
    rows = fixture_rows(records)
    result = labels(records, rows, list(TIERS))
    assert result[records[0].id] == "small"
    grid = observations(records, rows, list(TIERS))
    oracle = metrics(grid, result, list(TIERS))
    assert oracle["pass_rate"] == 1 and oracle["over_routing_rate"] == 0
    assert metrics(grid, dict.fromkeys(grid, "small"), list(TIERS))["under_routing_rate"] > 0
    assert wilson(0, 0) == [0, 1]
    with pytest.raises(ValueError):
        metrics({}, {}, list(TIERS))
    model = artifact()
    path = tmp_path / "artifact.json"
    path.write_text(model.model_dump_json())
    loaded = MLArtifact.load(path, set(TIERS))
    assert loaded.predict(extract(chat("hi")))["powerful"] > 0.999
    router = Router(registry(), path)
    assert router.decide(chat("hi"), replace(context(), routing_engine="ml")).engine == "ml"
    with pytest.raises(ValueError):
        MLArtifact.load(path, {"small"})
    assert sigmoid(-1000) == 0 and sigmoid(1000) == 1


@pytest.mark.parametrize("change", ["threshold", "dimension", "order", "version"])
def test_artifact_rejects_invalid_metadata(tmp_path: Path, change: str) -> None:
    model = artifact()
    if change == "threshold":
        model.thresholds["balanced"] = 1.1
    elif change == "dimension":
        model.models["small"].weights[-1] = 1
    elif change == "order":
        model.tiers.reverse()
    else:
        model = model.model_copy(update={"feature_version": "incompatible"})
    path = tmp_path / "bad.json"
    path.write_text(model.model_dump_json())
    assert Router(registry(), path).artifact is None


def test_json_schema_verifier() -> None:
    pytest.importorskip("jsonschema")
    spec = {
        "type": "schema",
        "schema": {
            "type": "array",
            "minItems": 2,
            "maxItems": 2,
            "uniqueItems": True,
            "items": {"type": "string", "pattern": "planet"},
        },
    }
    assert verify('["planet1","planet2"]', spec).passed
    assert not verify('["planet1",4]', spec).passed
    assert not verify('["planet1","planet1"]', spec).passed
    assert not verify(
        "[]", {"type": "schema", "schema": {"$ref": "https://example.invalid/schema"}}
    ).passed
    assert (
        verify("[]", {"type": "schema", "schema": {"type": "invalid"}}).reason == "invalid_schema"
    )


def test_json_verifier_rejects_non_json_numbers_and_bool_fields() -> None:
    assert not verify('{"value":true}', {"type": "json", "fields": {"value": 1}}).passed
    assert not verify('{"value":NaN}', {"type": "json", "fields": {"value": 1}}).passed


def test_router_latency_budget() -> None:
    import time

    router = Router(registry())
    router.artifact = artifact()
    requests = [chat(r.messages[0].text, max_tokens=256) for r in build()]
    for engine, budget in (("rules", 3000), ("ml", 6000)):
        timings = []
        ctx = replace(context(), routing_engine=engine)
        for request in requests:
            began = time.perf_counter_ns()
            router.decide(request, ctx)
            timings.append((time.perf_counter_ns() - began) / 1000)
        assert sorted(timings)[int(len(timings) * 0.95)] < budget
