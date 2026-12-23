# Run deterministic quality checks first

## Context

A provider judge adds request cost, latency and another source of uncertainty.

## Decision

Evaluate available deterministic checks first. Keep the optional provider judge disabled unless an operator enables the relevant policy and configuration.

## Consequences

Deterministic checks have limited coverage. Scripted results verify escalation behavior, while general provider quality remains unqualified.
