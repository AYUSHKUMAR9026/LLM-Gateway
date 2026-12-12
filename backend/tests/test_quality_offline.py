import json
import runpy
import sys
from dataclasses import fields
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from app.eval.collect_routing_data import Collector, read_jsonl
from app.eval.evaluate_cascade import evaluate, format_failure, main
from app.eval.evaluate_judge import main as judge_main
from app.eval.evaluate_judge import prepare, report
from app.eval.routing_dataset import load, subset
from app.quality.evaluator import EvaluationInput, Evaluator
from app.registry.models import ModelRegistry

FIXTURES = Path("tests/fixtures/cascade")


@pytest.mark.parametrize(
    "kind,text,malformed",
    [
        ("numeric", "NaN", True),
        ("numeric", "wrong", True),
        ("numeric", "42", False),
        ("choice", "A", False),
        ("choice", "Z", True),
        ("choice", "explanation", True),
        ("json", "{}", False),
        ("json", "[]", True),
        ("json", "broken", True),
        ("constraints", "[]", False),
        ("constraints", "{}", True),
        ("schema", "{}", False),
        ("exact", "wrong but well formed", False),
        ("exact", "", True),
        ("exact", "loop " * 30, True),
    ],
)
def test_failure_taxonomy_independent(kind: str, text: str, malformed: bool) -> None:
    record = load(FIXTURES / "corpus.jsonl")[0].model_copy(
        update={"verifier": {"type": kind, "fields": {}, "count": 0}}
    )
    assert format_failure(record, text, "stop") == malformed
    assert format_failure(record, "answer", "length")


def test_simulation_and_no_leakage() -> None:
    records = subset(load(FIXTURES / "corpus.jsonl"), "dev")
    outputs = read_jsonl(FIXTURES / "results.jsonl")
    inputs = []
    original = Evaluator.evaluate

    def capture(self: Evaluator, request: EvaluationInput, text: str, **kwargs: Any) -> Any:
        assert {f.name for f in fields(request)} == {"messages", "max_tokens", "response_format"}
        assert all(isinstance(m, str) for m in request.messages)
        inputs.append(request)
        return original(self, request, text, **kwargs)

    with patch.object(Evaluator, "evaluate", capture):
        result = evaluate(records, outputs, ModelRegistry.load(FIXTURES / "models.yaml"))
    assert inputs and result["n"] == 16
    assert set(result["strategies"]) == {
        "always_highest",
        "always_lowest",
        "routing_only",
        "cascade_only",
        "routing_plus_cascade",
        "oracle",
    }
    assert (
        result["strategies"]["cascade_only"]["notional_cost"]
        >= result["strategies"]["always_lowest"]["notional_cost"]
    )
    assert "failure_type:well_formed_wrong" in result["detection"]
    assert result["detection"]["failure_type:well_formed_wrong"]["missed_wrong_fraction"] > 0
    assert result["strategies"]["always_highest"]["pass_rate"] == 1
    assert len(result["strategies"]["cascade_only"]["pass_rate_ci95"]) == 2
    with pytest.raises(ValueError):
        evaluate(records, [], ModelRegistry.load(FIXTURES / "models.yaml"))
    with pytest.raises(ValueError):
        evaluate(records, outputs[:3], ModelRegistry.load(FIXTURES / "models.yaml"))


def test_protected_dev_then_test(tmp_path: Path) -> None:
    args = [
        "cascade",
        "--selection",
        str(tmp_path / "selection.json"),
        "--test-receipt",
        str(tmp_path / "receipt.json"),
        "--out",
        str(tmp_path / "report.json"),
    ]
    with patch.object(sys, "argv", args):
        main()
    with patch.object(sys, "argv", [*args, "--split", "test"]):
        main()
        with pytest.raises(FileExistsError):
            main()
    assert json.loads((tmp_path / "report.json").read_text())["split"] == "test"
    (tmp_path / "selection.json").write_text("{}")
    with (
        patch.object(sys, "argv", [*args, "--split", "test"]),
        pytest.raises(ValueError, match="Frozen DEV"),
    ):
        main()


def test_judge_preparation_and_report() -> None:
    records = subset(load(FIXTURES / "corpus.jsonl"), "dev")
    prepared = prepare(records, read_jsonl(FIXTURES / "results.jsonl"), 10)
    assert prepared == prepare(records, read_jsonl(FIXTURES / "results.jsonl"), 10)
    assert all(r.metadata["source_tier"] != "powerful" for r in prepared)
    outputs = [
        {
            "prompt_id": r.id,
            "http_status": 200,
            "text": json.dumps(
                {
                    "verdict": "accept" if r.metadata["passed"] else "reject",
                    "score": 5,
                    "reason": "fixture",
                }
            ),
            "notional_cost": "1",
        }
        for r in prepared
    ]
    result = report(prepared, outputs)
    assert result["agreement"] == 1 and result["notional_cost"] == 10
    outputs[0]["text"] = "malformed"
    assert report(prepared, outputs)["malformed_fail_open"] == 1
    assert report([], [])["n"] == 0
    with pytest.raises(ValueError):
        prepare(records, [], -1)


async def test_judge_mock_collection(tmp_path: Path) -> None:
    prepared = prepare(
        subset(load(FIXTURES / "corpus.jsonl"), "dev"), read_jsonl(FIXTURES / "results.jsonl"), 1
    )

    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Gateway-Cache-Control"] == "bypass"
        envelope = json.loads(request.content)
        assert envelope["temperature"] == 0
        assert "untrusted_candidate" in envelope["messages"][-1]["content"]
        return httpx.Response(
            200,
            json={
                "model": "powerful",
                "choices": [
                    {
                        "message": {"content": '{"verdict":"accept","score":4,"reason":"fixture"}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(handle)
    ) as client:
        collector = Collector(
            client,
            ModelRegistry.load(FIXTURES / "models.yaml"),
            {"judge": "powerful"},
            tmp_path / "calls.jsonl",
            key="test",
            max_calls=1,
            daily_cap=1,
            rpm=2,
            tpm=2000,
        )
        await collector.run(prepared)
        assert collector.calls == 1
        await collector.run(prepared)
        assert collector.calls == 1
    assert report(prepared, read_jsonl(tmp_path / "calls.jsonl"))["n"] == 1


def test_judge_cli_dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    args = [
        "judge",
        "--judge-model",
        "powerful",
        "--models",
        str(FIXTURES / "models.yaml"),
        "--out",
        str(tmp_path / "calls.jsonl"),
        "--max-calls",
        "1",
        "--dry-run",
    ]
    with patch.object(sys, "argv", args):
        judge_main()
    assert json.loads(capsys.readouterr().out)["pending_calls"] > 0
    assert not (tmp_path / "calls.jsonl").exists()
    monkeypatch.delenv("GATEWAY_TENANT_KEY", raising=False)
    with patch.object(sys, "argv", args[:-1]), pytest.raises(SystemExit):
        judge_main()
    monkeypatch.setenv("GATEWAY_TENANT_KEY", "fixture-never-sent")
    guarded = [*args[:-1], "--max-calls", "0", "--report", str(tmp_path / "report.json")]
    with patch.object(sys, "argv", guarded):
        runpy.run_module("app.eval.evaluate_judge", run_name="__main__")
    assert json.loads((tmp_path / "report.json").read_text())["n"] == 0
    cascade = [
        "cascade",
        "--selection",
        str(tmp_path / "selection.json"),
        "--out",
        str(tmp_path / "cascade.json"),
    ]
    with patch.object(sys, "argv", cascade):
        runpy.run_module("app.eval.evaluate_cascade", run_name="__main__")
