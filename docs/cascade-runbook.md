# Phase 9 cascade runbook (implementation in progress)

Quality evaluation is not a correctness guarantee. Deterministic checks detect
some formatting, syntax and arithmetic failures. They miss well-formed wrong
answers, including factual errors. English-oriented prompt patterns skip uncertain
interpretations. No real-provider measurements are claimed here.

The runtime evaluator accepts only message text, generation parameters and answer
text/metadata. It cannot receive corpus verifier specifications or expected answers.
Offline tools must run the evaluator before joining predictions to verifier labels.
Python blocks are parsed with `ast.parse`; generated code is never executed.
Arithmetic uses bounded whitelisted AST traversal, without names, calls or powers.

| Check | Severity | Scope |
| --- | --- | --- |
| Empty | Hard | Whitespace-only output |
| Truncation | Hard | `length`, except explicit client caps of at most 128 tokens |
| Degeneration | Soft/hard | Repeated trigrams, tokens and lines; versioned thresholds |
| Language | Soft | Dominant script mismatch; translation requests skipped |
| Refusal | Soft | Recorded; neutral by default |
| Structured | Hard | JSON parse, fence stripping and bounded safe schema validation |
| Constraints | Hard | High-confidence counts, labels, required/forbidden quoted keywords |
| Task | Hard | Option/label, code block, Python syntax, JSON block, numeric presence |
| Arithmetic | Hard | Strict expression/simple sum/product/difference and unambiguous numeric answer |
| Plausibility | Soft | Extreme length mismatch for explicit detail/brevity requests |

Hard failures reject; soft failures yield uncertain; passing and skipped checks
accept. Skips are neutral. Refusal escalates only when explicitly configured.
The default scan bound is 20,000 characters for both prompt and response. JSON
beyond this bound is skipped rather than incorrectly rejecting a partial document.
Schemas containing references, patterns or combinatorial keywords are skipped:
runtime evaluation never resolves network references or runs unbounded regexes.
Evaluator exceptions accept and increment a failure counter.

The strict quality profile cache namespace is intentionally conservative: one
profile never serves another. Effective routing policy and raw tier hint also
separate `auto` exact keys and semantic fingerprints. The `v3` exact namespace
invalidates prior exact entries. Generation invalidation remains available.

Validation from the repository root works in bash and PowerShell:

```sh
docker compose up --detach --wait postgres redis redis-cache
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen pytest
```

Real collection, real judge evaluation and real-model quality results: **PENDING**.
Never start a large real-model job as part of local qualification. Judge execution
will send both prompt and candidate answer to the configured provider when enabled.

Deferred to later phases: observability (10), dashboard (11), system benchmarking
(12). Streaming cascades, generated-code execution, reward models and human review
UI are out of scope.
