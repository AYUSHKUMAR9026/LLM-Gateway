# Bound local embedding work

## Context

Semantic lookup needs embeddings, and CPU saturation can delay unrelated work.

## Decision

Use local embeddings and admit work against queue and deadline limits. Shed semantic work when the queue or deadline cannot accommodate it.

## Consequences

Mock mode can use a fake embedder. Local semantic serving requires optional model assets and capacity planning.
