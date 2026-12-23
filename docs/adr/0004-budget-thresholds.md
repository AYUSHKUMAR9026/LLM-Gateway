# Treat hard budgets as admission thresholds

## Context

Estimates and actual token usage can differ, and admitted work can settle after the next request starts.

## Decision

Soft budgets expose a warning. Hard budgets evaluate accounted spend and active reservations at admission. Actual settlement can move spend above the threshold.

## Consequences

Hard budgets reject later admissions at the threshold. This is an admission control and cannot guarantee an exact invoice ceiling.
