# Use a separate Redis for exact cache

## Context

Exact responses are disposable. Limit and reservation state needs a separate persistence and eviction policy.

## Decision

Use a dedicated cache Redis and separate clients, pools and health state.

## Consequences

Cache eviction or saturation has a separate failure domain. Operators provision and monitor two Redis instances.
