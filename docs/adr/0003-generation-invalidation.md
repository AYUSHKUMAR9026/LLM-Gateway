# Invalidate with cache generations

## Context

Deleting individual keys does not fence concurrent writers or readers on other workers.

## Decision

Include tenant, model and tag generations in cache identity. Persist generation bumps and notify workers with Redis. Periodic refresh covers missed notifications.

## Consequences

A generation bump replaces the namespace. Old entries still require expiry or cleanup. Exact deletion remains best effort around concurrent writes.
