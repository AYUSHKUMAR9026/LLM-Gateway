"""Compare CPU dynamic-int8 ONNX and torch on the same local MiniLM weights."""

import argparse
import importlib
import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from app.core.config import Settings
from scripts.diagnose_semantic_cpu import environment, varied_text


def compare(output: Path) -> None:
    torch = importlib.import_module("torch")
    ort = importlib.import_module("onnxruntime")
    quantization = importlib.import_module("onnxruntime.quantization")
    transformers = importlib.import_module("sentence_transformers")
    torch.set_num_threads(1)
    model = transformers.SentenceTransformer(
        str(Settings().cache_model_path), device="cpu", local_files_only=True
    )

    module_type: Any = torch.nn.Module

    class EmbeddingModel(module_type):  # type: ignore[misc]
        def __init__(self) -> None:
            super().__init__()
            self.transformer = model[0].auto_model

        def forward(self, input_ids: Any, attention_mask: Any, token_type_ids: Any) -> Any:
            tokens = self.transformer(
                input_ids=input_ids, attention_mask=attention_mask, token_type_ids=token_type_ids
            )[0]
            mask = attention_mask.unsqueeze(-1).to(tokens.dtype)
            pooled = (tokens * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1)
            return torch.nn.functional.normalize(pooled, dim=1)

    inputs = ("input_ids", "attention_mask", "token_type_ids")
    with tempfile.TemporaryDirectory() as work:
        fp32_path = Path(work) / "minilm.onnx"
        int8_path = Path(work) / "minilm-int8.onnx"
        example = model.tokenize(["Export an example sentence.", "Another sentence."])
        torch.onnx.export(
            EmbeddingModel().eval(),
            tuple(example[name] for name in inputs),
            str(fp32_path),
            input_names=list(inputs),
            output_names=["embedding"],
            dynamic_axes={
                **{name: {0: "batch", 1: "tokens"} for name in inputs},
                "embedding": {0: "batch"},
            },
            opset_version=17,
            dynamo=False,
        )
        quantization.quantize_dynamic(
            str(fp32_path),
            str(int8_path),
            weight_type=quantization.QuantType.QInt8,
            op_types_to_quantize=["MatMul"],
        )
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(int8_path), sess_options=options, providers=["CPUExecutionProvider"]
        )

        samples = [
            varied_text(i)
            if i % 2
            else f"Request {i}: café, 東京, invoices, and result {-i / 100:.2f}."
            for i in range(200)
        ]
        trials = []
        for batch_size in (1, 4, 8, 16):
            torch_times = []
            onnx_times = []
            cosines: list[float] = []
            for start in range(0, len(samples), batch_size):
                batch = samples[start : start + batch_size]
                began = time.perf_counter()
                reference = model.encode(batch, batch_size=batch_size, normalize_embeddings=True)
                torch_times.append((time.perf_counter() - began) * 1000)
                began = time.perf_counter()
                tokenized = model.tokenize(batch)
                output_vectors = session.run(None, {n: tokenized[n].numpy() for n in inputs})[0]
                onnx_times.append((time.perf_counter() - began) * 1000)
                cosines.extend(
                    float((a * b).sum()) for a, b in zip(reference, output_vectors, strict=True)
                )
            trials.append(
                {
                    "batch_size": batch_size,
                    "torch_ms": torch_times,
                    "onnx_ms": onnx_times,
                    "speedup": sum(torch_times) / sum(onnx_times),
                    "mean_cosine": statistics.mean(cosines),
                    "min_cosine": min(cosines),
                    "cosines": cosines,
                }
            )
            output.write_text(json.dumps({"environment": environment(torch), "trials": trials}))
            print(batch_size, trials[-1]["speedup"], trials[-1]["min_cosine"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    compare(parser.parse_args().output)
