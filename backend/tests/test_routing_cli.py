import json
import runpy
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from test_routing import registry
from test_routing_eval import artifact, fixture_rows

from app.eval import build_routing_corpus, collect_routing_data, evaluate_routing, train_router
from app.eval.build_routing_corpus import build
from app.eval.collect_routing_data import Collector, append, read_jsonl
from app.eval.routing_dataset import Prompt, load, subset
from app.routing.ml import MLArtifact


@pytest.mark.parametrize(
    "module", ["build_routing_corpus", "collect_routing_data", "train_router", "evaluate_routing"]
)
def test_module_entrypoints_help(module: str) -> None:
    with patch.object(sys, "argv", [module, "--help"]), pytest.raises(SystemExit) as result:
        runpy.run_module("app.eval." + module, run_name="__main__")
    assert result.value.code == 0


def files(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    corpus, results, model, weights = [
        tmp_path / name
        for name in ("corpus.jsonl", "results.jsonl", "models.json", "artifact.json")
    ]
    records = build()
    corpus.write_text("".join(r.model_dump_json() + "\n" for r in records))
    results.write_text("".join(json.dumps(row) + "\n" for row in fixture_rows(records)))
    model.write_text(registry().model_dump_json(exclude_none=True))
    weights.write_text(artifact().model_dump_json())
    return corpus, results, model, weights


def test_corpus_adapter_and_cli_errors(tmp_path: Path) -> None:
    record = build()[0].model_copy(update={"id": "custom", "group_id": "custom-family"})
    imported = tmp_path / "import.jsonl"
    imported.write_text(record.model_dump_json())
    out = tmp_path / "merged.jsonl"
    with patch.object(sys, "argv", ["build", "--out", str(out), "--import-jsonl", str(imported)]):
        build_routing_corpus.main()
    assert len(load(out)) == 641
    imported.write_text(build()[0].model_dump_json())
    with (
        patch.object(sys, "argv", ["build", "--out", str(out), "--import-jsonl", str(imported)]),
        pytest.raises(ValueError),
    ):
        build_routing_corpus.main()
    bad = [record, record.model_copy(update={"id": "second", "category": "different"})]
    imported.write_text("\n".join(r.model_dump_json() for r in bad))
    with pytest.raises(ValueError, match="span categories"):
        load(imported)


def test_collection_cli_dry_run_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus, _, model, _ = files(tmp_path)
    out = tmp_path / "new-results.jsonl"
    argv = [
        "collect",
        "--corpus",
        str(corpus),
        "--models",
        str(model),
        "--out",
        str(out),
        "--tiers",
        "small,powerful",
        "--max-calls",
        "20",
        "--rpm",
        "2",
        "--tpm",
        "2000",
        "--daily-cap",
        "100",
    ]
    monkeypatch.delenv("GATEWAY_TENANT_KEY", raising=False)
    with patch.object(sys, "argv", argv + ["--dry-run"]):
        collect_routing_data.main()
    report = json.loads(capsys.readouterr().out)
    assert report["pending_calls"] == 1280 and report["batch_calls"] == 20
    assert report["estimated_seconds"] >= 600 and not out.exists()
    with patch.object(sys, "argv", argv), pytest.raises(SystemExit):
        collect_routing_data.main()
    for extra in (["--tiers", "bad"], ["--tier-model", "small=powerful"]):
        with patch.object(sys, "argv", argv + extra + ["--dry-run"]), pytest.raises(SystemExit):
            collect_routing_data.main()

    async def run(self: Collector, records: list[Prompt]) -> dict[str, Any]:
        return {"calls": 0}

    monkeypatch.setenv("GATEWAY_TENANT_KEY", "fixture")
    monkeypatch.setattr(Collector, "run", run)
    with patch.object(sys, "argv", argv):
        collect_routing_data.main()


def test_training_cli_excludes_test_before_fitting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus, results, _, _ = files(tmp_path)
    out = tmp_path / "trained.json"

    def fit(
        train: list[Prompt],
        dev: list[Prompt],
        rows: list[dict[str, Any]],
        tiers: list[str],
        retention: float,
    ) -> MLArtifact:
        test_ids = {r.id for r in subset(load(corpus), "test")}
        assert not test_ids.intersection(r.id for r in train + dev)
        assert not test_ids.intersection(r["prompt_id"] for r in rows)
        return artifact()

    monkeypatch.setattr(train_router, "fit", fit)
    argv = ["train", "--corpus", str(corpus), "--results", str(results), "--out", str(out)]
    with patch.object(sys, "argv", argv):
        train_router.main()
    assert MLArtifact.model_validate_json(out.read_text()).dataset_hash != "fixture-only"
    with patch.object(sys, "argv", argv + ["--tiers", "powerful,small"]), pytest.raises(SystemExit):
        train_router.main()


def test_evaluation_cli_loco_and_single_use_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus, results, model, weights = files(tmp_path)
    out, receipt = tmp_path / "report.json", tmp_path / "test-receipt.json"
    categories = []

    def fit(
        train: list[Prompt], dev: list[Prompt], rows: list[dict[str, Any]], tiers: list[str]
    ) -> MLArtifact:
        assert len({r.category for r in train}) == 7
        assert {r.category for r in dev} == {r.category for r in train}
        categories.append(1)
        return artifact()

    monkeypatch.setattr(train_router, "fit", fit)
    argv = [
        "evaluate",
        "--corpus",
        str(corpus),
        "--results",
        str(results),
        "--models",
        str(model),
        "--artifact",
        str(weights),
        "--out",
        str(out),
        "--test-receipt",
        str(receipt),
    ]
    with patch.object(sys, "argv", argv + ["--leave-one-category-out"]):
        evaluate_routing.main()
    assert len(categories) == 8 and out.with_suffix(".md").exists()
    frozen = MLArtifact.model_validate_json(weights.read_text())
    with patch.object(sys, "argv", argv + ["--split", "test"]):
        evaluate_routing.main()
    evaluated = MLArtifact.model_validate_json(weights.read_text())
    assert evaluated.models == frozen.models and evaluated.thresholds == frozen.thresholds
    assert evaluated.test_metrics
    assert receipt.exists()
    assert not any("threshold_" in k for k in json.loads(out.read_text())["metrics"])
    with patch.object(sys, "argv", argv + ["--split", "test"]), pytest.raises(FileExistsError):
        evaluate_routing.main()
    with (
        patch.object(sys, "argv", argv + ["--split", "test", "--leave-one-category-out"]),
        pytest.raises(SystemExit),
    ):
        evaluate_routing.main()


@pytest.mark.parametrize("statuses", [[503, 200], [400], [0, 200], [200]])
async def test_collection_errors_caps_and_tail(tmp_path: Path, statuses: list[int]) -> None:
    sequence = iter(statuses)

    async def handler(request: httpx.Request) -> httpx.Response:
        status = next(sequence, 200)
        if status == 0:
            raise httpx.ConnectError("Never persisted: secret URL", request=request)
        return httpx.Response(status, json={"invalid": True})

    async def sleep(_: float) -> None:
        pass

    out = tmp_path / "output.jsonl"
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://gateway"
    ) as client:
        collector = Collector(
            client,
            registry(),
            {"small": "small"},
            out,
            key="secret",
            max_calls=2,
            daily_cap=2,
            concurrency=2,
            rpm=100000,
            tpm=10000000,
            sleep=sleep,
        )
        assert not await Collector(
            client, registry(), {}, out, key="", max_calls=0, daily_cap=0, rpm=1, tpm=1000
        ).reserve_call()
        stopped = Collector(
            client,
            registry(),
            {"small": "small"},
            tmp_path / "stopped.jsonl",
            key="",
            max_calls=0,
            daily_cap=0,
            rpm=1,
            tpm=1000,
        )
        await stopped.collect_item(stopped.pending(build()[:1])[0])
        assert not stopped.out.exists()
        collector.today = "yesterday"
        await collector.run(build()[:1])
        assert collector.calls <= 2
        assert "secret" not in out.read_text()
        assert read_jsonl(out)[-1]["error_type"]
        with pytest.raises(ValueError):
            Collector(
                client, registry(), {}, out, key="", max_calls=-1, daily_cap=1, rpm=1, tpm=100
            )
    out.write_text('{"one":1}')
    append(out, {"two": 2})
    assert len(read_jsonl(out)) == 2
    out.write_text("bad\n{}\n")
    with pytest.raises(json.JSONDecodeError):
        read_jsonl(out)
