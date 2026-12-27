# Phase 14.1 semantic cache matching

## Runtime investigation

Three BYOK requests using automatic routing and reasoning selected GPT-OSS 20B. Their nearest stored candidates and diagnostic scores were:

| Request | Nearest candidate | Cosine similarity |
|---|---|---:|
| `2+3` | `2+2` | 0.90448671 |
| `what is 2+3` | `what is 2+2` | 0.86704307 |
| `what is the ans of 2+3` | `what is the ans of 2+2` | 0.89392769 |

The numeric guard correctly rejected all three. The previous repository returned one nearest vector and stopped after rejection. All three complete `2+3` answers were stored under the same context and model namespace. The workspace was configured for shadow mode and the platform serving flag was false. Shadow evaluates candidates while continuing provider execution.

## Matching

The unchanged offline CPU embedding model is `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions). Ordinary vector acceptance retains the platform's minimum similarity threshold of 0.95 and the existing MatchGuard and definition-scope checks. Migration 0022 adds an indexed, versioned equivalence signature and backfills existing eligible source text. The lookup prioritizes signatures within the tenant, scope, selected model, context, embedding model, cache generations, TTL and configuration revision. It then considers up to eight candidates, rather than stopping at the nearest rejected vector.

Verified equivalence recognizes a closed grammar of standalone two-operand integer arithmetic with `+`, `-`, `*`, `/`, multiplication and division symbols, and explicitly supported question wrappers. It preserves operand order, digits and operator; units, additional instructions, context, negation and output restrictions are excluded. Cached arithmetic answers must agree with exact rational arithmetic. A separate narrow verifier recognizes standalone definitions of an identical, case-sensitive subject. These verifiers provide an independent reason to accept a candidate below the ordinary vector threshold. The raw cosine score is still reported. Existing MatchGuard checks run on the normalized question; no arbitrary code is executed. The proof path requires a single user message without an explicit response format. All existing admission, routing, reasoning, model and freshness constraints still apply.

The cache page and Playground expose the configured mode, raw similarity, match method, number of candidates checked, shadow outcome and separate semantic persistence status. A shadow `would_hit` is a provider response with no accounted cache savings. `hit-semantic` is a served response with zero provider attempts and zero accounted provider tokens/cost. The `verified_arithmetic`, `verified_definition` and `vector_threshold` methods distinguish the acceptance mechanism. A vector persistence failure is distinct from an exact Redis write failure.

## Bounded safety evidence

The fresh 416-pair synthetic evaluation used real offline CPU embeddings and mocked cached responses. It contained 96 labelled equivalent pairs and 320 negative examples, including different numbers, operations, units, tasks, entities, dates, output restrictions, negation, personalization and incorrect arithmetic answers. No threshold was changed using previously exposed held-out data.

| Metric | Previous acceptance | Updated acceptance |
|---|---:|---:|
| True positives | 16 | 80 |
| False positives | 0 | 0 |
| True negatives | 320 | 320 |
| False negatives | 80 | 16 |
| False-hit rate (FP / negatives) | 0.00% | 0.00% |
| Precision | 100% | 100% |
| Recall | 16.67% | 83.33% |

The point estimate meets the 1% target for these examples. The synthetic examples share templates and do not establish representative production qualification, particularly given the previous 3/144 false hits. General paraphrases beyond the narrow supported scope may miss. Semantic serving therefore remains experimental and disabled by default. A reranker was not added because the strict verifier addresses the observed failures without additional model overhead.

Reproduce the evaluation after starting the stack:

```powershell
Get-Content -Raw backend/scripts/evaluate_semantic_equivalence.py | docker exec -i gateway-byok-demo-api-1 python -
```

An isolated integration test with the real model, PostgreSQL, Redis and mocked Groq verified a seed miss, semantic hits returning `5` with zero additional generation calls (including streaming), zero accounted tokens and cost, shadow provider execution and a cross-tenant miss. The optional `PHASE141_LOCAL_MODEL_PATH` environment variable selects the baked/local model for `tests/test_customer_auth.py -k verified_arithmetic_serving`; the deterministic CI version uses fake embeddings solely for testing. No billable inference was needed. The rebuilt running database reported migration 0022 and eight preserved semantic rows, all indexed. A read-only diagnostic against the historical arithmetic entries accepted `Calculate 2+3` via verified arithmetic at cosine 0.82396503, without executing a provider.

## Controlled manual verification

The regular start command remains `./scripts/start-real.ps1`. To rebuild the updated API and dashboard:

```powershell
.\scripts\start-real.ps1 -UpdateApi -UpdateDashboard
```

An administrator can enable the experimental serving capability for a controlled demonstration:

```powershell
$env:BYOK_SEMANTIC_SERVING_ENABLED = 'true'
.\scripts\start-real.ps1
```

Ensure the workspace's administrator policy permits semantic serving. In Models and optimization select **Exact + semantic (experimental)**, leave the vector threshold at 0.95 and save. In Playground use Single request, Auto model, Automatic reasoning effort, temperature 0 and the same token limit throughout. Ensure GPT-OSS 20B is selected and wait for cache storage after seeding. With a fresh cache, submit `2+3` once, then `What is 2 + 3?`, `Calculate 2+3`, and `what is the ans of 2+3`. The first complete response can incur one provider call. Subsequent compatible requests should show `hit-semantic`, `verified_arithmetic`, answer `5`, and zero additional provider attempts. A different expression such as `2+4` should miss unless independently cached. In shadow mode, a compatible paraphrase displays `would_hit` and still executes a provider. Exact repeats continue to serve exact hits.

Different effective reasoning, selected model, configuration, freshness or generation namespaces can still cause legitimate misses. Use the existing request details to inspect the precise outcome. To return to shadow-only platform behavior set `BYOK_SEMANTIC_SERVING_ENABLED` to `false` and restart. Existing accounts, credentials and volumes remain in place.
