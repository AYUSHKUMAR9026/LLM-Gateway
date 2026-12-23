# Keep circuit breakers per process

## Context

The executor needs to exclude unhealthy deployments without a coordination call on every attempt.

## Decision

Keep deployment breaker and probe state in each process.

## Consequences

Workers can observe and recover from outages at different times. A restart clears the local state.
