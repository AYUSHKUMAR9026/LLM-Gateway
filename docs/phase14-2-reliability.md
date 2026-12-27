# Phase 14.2 Redis reliability and self-service semantic caching

## Confirmed incident

The running Playground request `df563e62-6f51-4ffd-a631-697ccb942dce` returned HTTP 503 `redis_unavailable` at 11:21:54 UTC. The API's `/admin/redis` trace recorded one Redis command, an `EVAL` before provider execution taking 34.379 ms. Its runtime counter recorded one timeout. The configured Redis command and connect deadlines were 25 ms. The acquisition used the async Redis pool and a wall-clock timeout on the application event loop. It was therefore exposed to application scheduling latency, unlike the existing accounting script worker.

Redis remained healthy and accessible, with 44 connected clients against the server limit of 10,000, no rejected connections, no blocked clients and no remaining BYOK concurrency lease keys at inspection. Redis reported mean EVAL CPU time of 115 microseconds across its command history. The API used about 405 MiB of memory on a 7.47 GiB Docker VM at inspection. Local embedding inference already ran on a dedicated CPU worker. The trace confirms a client-side deadline failure, but cannot distinguish event-loop scheduling, transient transport latency or OS scheduling as the underlying source of that additional wait. There was no recorded server outage or evidence of pool exhaustion at inspection.

## Recovery

Acquisition and release execute on the existing dedicated Redis I/O worker, using the same 25 ms socket deadline independently of the HTTP event loop. Acquisition remains bounded by the remaining gateway request deadline. The atomic Lua script removes expired leases, checks the existing request identifier before the capacity limit, and reserves only when capacity is available. The same identifier makes a lost-reply retry idempotent. Only these idempotent lease operations retry one transient transport failure; rate and budget reservations retain the existing independent accounting semantics.

Cleanup registers the request identity before dispatch so ambiguous acquisitions can be removed. Release is idempotent and can probe the connection during a cooldown. Unacknowledged releases remain bounded by lease expiration. Successful Redis operations clear the failure guard. Failure logs include the safe operation name and error class; no Redis keys, prompts or credentials appear in these diagnostics. BYOK requests still fail closed if acquisition cannot be confirmed. A full workspace receives HTTP 429. No admission timeout was increased.

An isolated Redis container was paused for 250 ms with `CLIENT PAUSE ALL`. The new lease command returned unavailable after 53.73 ms (two 25 ms socket attempts), then the same runtime recovered with the cooldown still eligible for a cleanup probe. Capacity was enforced and the final lease count was zero. The existing production Redis container and its data were unaffected. Automated tests additionally kill only their own worker socket, simulate a lost reply after a committed acquisition and hold the entire async connection pool.

## Self-service

Normal real-provider startup enables the semantic capability. New customers default to Exact, and existing cache modes and data are retained. Customers can select **Exact + semantic (experimental)** independently in Models and optimization. The prior workspace-specific semantic policy field is accepted for compatibility with stored policy JSON but no longer gates serving. Current model, provider, rate, budget, context, cache freshness, tenant isolation and invalidation policies still apply. The 0.95 minimum vector threshold and Phase 14.1 verified matching rules remain unchanged.

For a platform incident, suspend semantic serving with:

```powershell
$env:BYOK_SEMANTIC_SERVING_ENABLED = 'false'
.\scripts\start-real.ps1
```

Configured semantic workspaces continue to perform shadow evaluation and exact hits, retaining their saved preference. Remove the emergency override to restore self-service capability on the next startup:

```powershell
Remove-Item Env:BYOK_SEMANTIC_SERVING_ENABLED -ErrorAction SilentlyContinue
.\scripts\start-real.ps1
```

Semantic serving remains experimental because the prior synthetic evaluation does not establish production qualification. No paid embedding service is required. For the arithmetic demonstration and limitations see [Phase 14.1](phase14-1-semantic.md).
