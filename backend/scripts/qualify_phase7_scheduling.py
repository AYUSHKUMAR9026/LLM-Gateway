"""Run isolated Topology A scheduling probes and five alternating paired trials."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase61", type=Path, required=True)
    parser.add_argument("--phase51", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    # Subprocesses run from a temporary snapshot, so CLI paths must be absolute.
    args.output = args.output.resolve()
    args.phase61 = args.phase61.resolve()
    args.phase51 = args.phase51.resolve()
    source = Path(__file__).resolve().parents[1]
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="phase7-scheduling-") as directory:
        snapshot = Path(directory)
        for folder in ("app", "scripts", "alembic"):
            shutil.copytree(
                source / folder, snapshot / folder, ignore=shutil.ignore_patterns("__pycache__")
            )
        for file in ("models.yaml", "pyproject.toml", "alembic.ini"):
            shutil.copy2(source / file, snapshot / file)
        command = [
            sys.executable,
            "-m",
            "scripts.benchmark_phase6",
            "--topology",
            "A",
            "--embedder",
            "sentence-transformers",
            "--baseline",
            str(args.phase51),
        ]
        for concurrency in (1, 5, 20):
            for label, build in (("before", args.phase61), ("after", snapshot)):
                subprocess.run(
                    [
                        *command,
                        "--probe",
                        "--concurrency",
                        str(concurrency),
                        "--source",
                        str(build),
                        "--output",
                        str(args.output / f"scheduling-{label}-c{concurrency}.json"),
                    ],
                    cwd=snapshot,
                    check=True,
                    env=os.environ.copy(),
                )
        subprocess.run(
            [
                *command,
                "--phase61",
                "--case",
                "miss-c5",
                "--case",
                "miss-c20",
                "--case",
                "disabled-p61",
                "--case",
                "exact",
                "--exact-baseline",
                str(args.phase61),
                "--output",
                str(args.output / "paired.json"),
            ],
            cwd=snapshot,
            check=True,
            env=os.environ.copy(),
        )


if __name__ == "__main__":
    main()
