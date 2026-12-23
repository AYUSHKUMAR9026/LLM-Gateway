# Split failure policy by what the dependency protects

## Context

Cache lookups and usage telemetry depend on network services. Limits and reservations also use Redis, but admission has financial and rate implications.

## Decision

Allow cache misses and best-effort telemetry when their dependencies fail. Reject unsafe admission when hard budgets apply or a Redis write may already have committed. The Redis fail-open setting can permit unmetered traffic for eligible tenants on a known unavailable path.

## Consequences

Optional work can degrade independently. A dependency outage can reject traffic that carries hard limits. Operators must review fail-open settings for their deployment.
