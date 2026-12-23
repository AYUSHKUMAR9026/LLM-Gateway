# Use rules routing by default

## Context

Tenant permissions and capability constraints apply regardless of how the router selects a tier.

## Decision

Filter for eligibility, then apply rules by default. Allow an explicit opt-in to the experimental ML artifact.

## Consequences

Rules are inspectable. ML needs offline qualification and monitoring, and real-provider quality remains unqualified.
