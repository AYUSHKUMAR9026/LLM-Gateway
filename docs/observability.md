# Observability (Phase 10)

## Redis carry-over

The Phase 9 final 10% trial reported 37 Redis errors and five blocked escalations.
Those errors were not classified at the time; their individual exception types
cannot be recovered retrospectively. Do not relabel them as proven timeouts.

The live Redis inspected on 2026-12-13 retained an EVALSHA SLOWLOG entry lasting
33,411 microseconds, longer than the unchanged 25 ms command timeout. At inspection,
`aof_delayed_fsync=0`, `latest_fork_usec=999`, rewrite inactive and last rewrite
successful. `/data` is the named Docker volume `llm-gateway_redis_data` on native
Linux storage, not the OneDrive workspace. These observations demonstrate a
server-side stall but do not prove fsync caused it. Old SLOWLOG entries contain
command arguments: export only command name, duration and timestamp.

Two application behaviors amplified infrastructure failures: top-up used an
asyncio deadline that included loop scheduling, unlike batched admission; and
both fail-open and fail-closed collapsed infrastructure failures into an
escalation block. Top-up now uses the existing I/O worker with its transport
deadline, and follows `REDIS_FAIL_OPEN`. Fail-open returns
`X-Gateway-Cascade: escalated_unreserved`, records that outcome and the Redis
skip reason in the durable request/cascade rows, and counts skipped accounting.
The original reservation estimate is unchanged; settlement uses actual total
usage, including escalations. Existing DB-led reconciliation repairs budget
totals. Initial unreserved admissions follow the same fail mode. Genuine rate,
hard-budget and expired-reservation refusals remain blocks. Fail-closed serves
the already completed cheaper answer with `escalation_blocked`.

Infrastructure errors are now classified as timeout, connection, script or other;
guard skips are counted separately. A 25 ms timeout cannot distinguish a server
stall, transport stall or client scheduling delay by itself. The local guard
skips calls after consecutive errors under fail-open; successful calls reset the
error streak. No default timeouts were increased.

Counters Redis uses AOF `appendfsync everysec`, explicit 100%/64 MB rewrite
thresholds and `no-appendfsync-on-rewrite yes`. The latter avoids competing fsync
work during rewrites but permits a larger loss window during a crash (potentially
the rewrite duration, not just one second). PostgreSQL usage logs remain the
durable source for budget repair; unlogged in-flight usage can still be lost.
Cache Redis remains non-persistent. Never put counters storage on a Windows bind
mount or assume AOF everysec provides synchronous durability.

### Reproducing the evidence

Run from the repository root in either bash or PowerShell:

```sh
docker compose up -d postgres redis redis-cache
uv run --directory backend --frozen python scripts/redis_evidence.py --output eval/reports/observability/redis-before.json
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
docker compose build --build-arg WITH_SEMANTIC=false tests
docker compose run --rm -T tests
```

The capture strips SLOWLOG arguments and client identities. Latency history runs
for five seconds; exit 143 or 124 records the intentional timeout. The JSON also
records exact persistence configuration and the mount location. Capture before
and after a benchmark and do not infer causality from a quiet post-run snapshot.
The current `redis-before.json` was captured after recreating the stopped Redis
service, so its SLOWLOG cannot corroborate the earlier 33,411 microsecond entry.
Its `aof_delayed_fsync=0`, no rewrite and `latest_fork_usec=0` describe that new
process only. Historical errors remain unclassified; new failures are classified
at their exception boundary.
