# Reserve and settle with a server-generated ID

## Context

Retries, cancellations and ambiguous writes can otherwise double-charge or lose an admission.

## Decision

Create an independent gateway request ID. Reserve before dispatch, settle on terminal usage, and use reconciliation for incomplete accounting. Keep the client request ID for correlation.

## Consequences

Internal retries can refer to the same reservation. A client resubmission creates a new request. Correctness also depends on reconciliation and reservation expiry.
