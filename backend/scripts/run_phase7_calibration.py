"""Manual real-model dev calibration using models prepared in a named volume."""

import argparse
import asyncio
import json
from pathlib import Path

from app.eval.calibrate import main

if __name__ == "__main__":
    paths = json.loads(Path("/models/verifiers.json").read_text())
    asyncio.run(
        main(
            argparse.Namespace(
                dataset=Path("eval/semantic_pairs.jsonl"),
                similarities=Path("eval/reports/similarities-dev.json"),
                output=Path("eval/reports/calibration-dev.json"),
                target=0.01,
                verifier_model=[Path(path) for path in paths.values()],
            )
        )
    )
