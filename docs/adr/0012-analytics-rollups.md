# Serve analytics from rollups

## Context

Repeated aggregation over raw request history competes with request processing.

## Decision

Maintain time-bucketed rollups and expose rollup freshness in the dashboard.

## Consequences

Analytics can lag ingestion. Rollups need monitoring and a rebuild path. Savings fields are estimates.
