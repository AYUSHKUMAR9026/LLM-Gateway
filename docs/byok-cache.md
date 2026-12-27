# Phase 14 BYOK caching

Phase 14.1 adds verified arithmetic and same-subject definition equivalence. See [semantic matching investigation and verification](phase14-1-semantic.md) for current behavior and experimental serving instructions.

## Exact cache investigation

On the existing real stack two controlled Groq GPT-OSS requests used identical messages, model, low reasoning effort, temperature 0 and 512 maximum tokens. Both returned HTTP 200 and one provider attempt. Both stored request diagnostics `response_finish_reason` with 512 completion tokens and Redis remained empty. A completion ending because of the token limit is intentionally ineligible for storage. The Playground also previously appended each prior user and assistant message to every submission, creating distinct keys.

A second controlled pair with 4096 maximum tokens returned a complete answer (`stop`) on the first request and an exact hit on the second. The provider request used 76 prompt and 1788 completion tokens, estimated cost $0.00129456. The hit had zero provider attempts, zero accounted tokens, zero cost and $0.00129456 saved cost. No customer credential was printed. The temporary verification keys were revoked. Three real generation calls were made altogether.

## Modes and safety

- Off disables reuse.
- Exact reuses complete, eligible responses. Single request mode sends only the current system and user prompts. Conversation mode retains turns and Reset history clears them.
- Exact + semantic shadow returns exact hits and evaluates eligible paraphrase misses without serving semantic candidates.
- Exact + semantic is experimental. New customer workspaces default to Exact and customers can opt into semantic serving themselves. The platform capability defaults to enabled; `BYOK_SEMANTIC_SERVING_ENABLED=false` is the platform-wide emergency suspension mechanism. A configured semantic workspace falls back to shadow during suspension and retains its saved preference. See [Phase 14.2 reliability and self-service](phase14-2-reliability.md).

BYOK uses real local Sentence Transformers `all-MiniLM-L6-v2` (384 dimensions). The existing CPU-only Torch dependency and baked model are loaded offline at API startup, with one worker and two intra-op threads. The first image build downloads dependencies and the approximately 90 MB model weights; the full image requires several GB. Runtime inference is local, with no paid embedding API. CPU and memory overhead depend on hardware. Redis commands have a 250 ms timeout in local BYOK Compose. Semantic lookup is bounded by 1 s total, 750 ms embedding and 200 ms vector query budgets in real Compose. Errors fall back to provider execution. Exact-only writes avoid embedding work. Semantic entries resolve their canonical vector row identity before publishing the Redis record, preserving hit accounting under concurrent writes.

Existing tenant, scope, model, parameters, system context, generation, connection revisions, freshness and quality policy checks remain in place. BYOK additionally binds the selected model. Eligible complete automatic fallbacks to equal-or-higher tiers may store an exact entry under the generating model when cascade verification is unnecessary. See [adaptive routing](phase15-routing.md). Semantic matching uses pgvector cosine similarity, the existing MatchGuard pipeline, the calibrated 0.95 minimum threshold and an additional conservative same-subject definition gate. Conversation contexts are exact-only. Shadow does not serve paraphrases. Migration 0020 adds separate lookup reason and exact write status fields to request logs without rewriting historical records. Cache diagnostics expose reasons and similarity, with provider-generation accounting derived from the request record. Completed response checks prevent storing truncated or incomplete outputs.

## Safety evidence

The prior held-out evaluation failed its target (3/144 false hits, 2.08%). A fresh bounded smoke evaluation using the unchanged 0.95 threshold and real CPU model accepted 3/4 safe examples, rejected 14/14 unsafe examples, including a negation with cosine 0.97545. This small test does not qualify the <=1% false-hit target. The gate intentionally limits recall and the fresh examples must not be used for threshold tuning. A second isolated integration check using the real model, pgvector and Redis, and a synthetic provider response observed a first miss, an exact hit, a semantic hit at 0.96657, an unsafe question miss, a cross-tenant miss, a shadow would-hit without serving, and a miss after generation invalidation. Reproduce the pair evaluation with `Get-Content -Raw backend/scripts/evaluate_byok_semantic.py | docker exec -i gateway-byok-demo-api-1 python -` in PowerShell. No LLM calls are needed.

## Manual Groq demonstration

Start with `./scripts/start-real.ps1 -UpdateApi -UpdateDashboard` in PowerShell. Later use `./scripts/start-real.ps1`. The script retains the existing keyring and volumes. In Models & optimization select an eligible Groq model, Exact, and save. In Playground select Single request, Groq GPT-OSS, low reasoning effort, temperature 0, 4096 maximum tokens and optionally streaming. Confirm charges. Invalidate the workspace cache first only if you intend to start with empty cache generations.

1. Ask `What is binary search?` and wait for its request record. Expect one provider attempt and a miss if the answer is uncached and completes normally.
2. Submit the same prompt with identical parameters. Expect exact hit and zero additional provider calls.
3. For an independently opted-in experimental semantic workspace, seed the original prompt after enabling semantic mode (a compatible exact hit can be promoted into the vector cache) and then ask `What does binary search mean?`. A semantic hit is conditional on score, safeguards and vector persistence. In shadow, expect provider execution with candidate diagnostics.
4. Ask `What is linear search?`. Expect miss unless already cached.
5. Ask `What is the time complexity of binary search?`. Expect miss unless separately cached.

A non-stop finish remains ineligible. Check cache reason and accounted cost in Request details. Wait for usage accounting to settle before reading savings. No real-provider semantic demonstration has been established by the exact-cache verification above.
