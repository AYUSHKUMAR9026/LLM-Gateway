"""Read outstanding holds in the isolated Phase 12B Redis namespace."""

import argparse
import asyncio
import os
import time
from pathlib import Path
from typing import Any

from redis.asyncio import Redis

from scripts.performance import REPORTS, evidence, write_json
from scripts.performance_http import ADMISSION_REDIS, CONTAINER


async def inspect() -> dict[str, Any]:
    report = evidence(
        "reservation-after-load-diagnostic",
        "B" if CONTAINER else "A",
        {
            "redis": "dedicated admission Redis",
            "scope": "synthetic perf-* namespaces",
        },
    )
    if CONTAINER:
        report["commit"] = os.environ["PERFORMANCE_COMMIT"]
    holds = []
    async with Redis.from_url(ADMISSION_REDIS, decode_responses=True) as client:
        async for key in client.scan_iter(match="perf-*:budget:*:reservations"):
            expiry = key.removesuffix(":reservations") + ":expiry"
            active = int(await client.execute_command("HLEN", key))
            expired = int(
                await client.execute_command("ZCOUNT", expiry, "-inf", int(time.time() * 1000))
            )
            holds.append(
                {
                    "fixture_key": key,
                    "hash_entries": active,
                    "expired_zset_entries": expired,
                    "hash_ttl_ms": await client.pttl(key),
                }
            )
        report["rate_hold_keys"] = sum(
            [1 async for _ in client.scan_iter(match="perf-*:rate-reservation:*")]
        )
    report["budget_reservation_hashes"] = holds
    report["budget_hash_entries"] = sum(row["hash_entries"] for row in holds)
    report["interpretation"] = (
        "A stopped benchmark process does not run its namespace's reaper. "
        "This snapshot cannot determine whether a live worker would reconcile the holds."
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPORTS / "raw" / "reservations.json")
    args = parser.parse_args()
    write_json(args.output, asyncio.run(inspect()))


if __name__ == "__main__":
    main()
