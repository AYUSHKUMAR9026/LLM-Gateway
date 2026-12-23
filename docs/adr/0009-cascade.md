# Cascade only before returning a non-streaming response

## Context

Once a partial answer reaches a client, substituting a later answer changes the stream contract.

## Decision

Permit quality escalation only for eligible non-streaming automatic requests, bounded by policy and the request deadline.

## Consequences

Eligible calls can have multiple attempts and associated cost. Streaming can use execution fallback before the first output, with no quality cascade.
