"""Capture content-free Redis diagnostics from the local Compose services."""

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def command(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=30)


def capture() -> dict[str, Any]:
    def cli(*args: str) -> str:
        return command("docker", "compose", "exec", "-T", "redis", "redis-cli", *args)

    slow = json.loads(cli("--json", "SLOWLOG", "GET", "128"))
    container = command("docker", "compose", "ps", "-q", "redis").strip()
    latency = subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "redis",
            "timeout",
            "5",
            "redis-cli",
            "--latency-history",
            "-i",
            "1",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return {
        "captured_at": datetime.now(UTC).isoformat(),
        "persistence": cli("INFO", "persistence"),
        "stats": cli("INFO", "stats"),
        "slowlog": [
            {"id": row[0], "timestamp": row[1], "duration_us": row[2], "command": row[3][0]}
            for row in slow
        ],
        "mounts": json.loads(
            command("docker", "inspect", container, "--format", "{{json .Mounts}}")
        ),
        "persistence_config": json.loads(
            cli("--json", "CONFIG", "GET", "append*", "no-appendfsync-on-rewrite", "auto-aof-*")
        ),
        "latency_history": latency.stdout,
        "latency_history_exit": latency.returncode,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(capture(), indent=2) + "\n", encoding="utf-8")
