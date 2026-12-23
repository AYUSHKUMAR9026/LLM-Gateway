# Keep dashboard sessions in the backend

## Context

The browser needs administrator access without storing an API bearer token in JavaScript.

## Decision

Issue and revoke admin sessions in the backend. The Next.js BFF uses the HttpOnly cookie to call the API server-side and validates browser mutations.

## Consequences

The backend owns expiration and revocation. The BFF and its origin configuration are part of the deployment's trust boundary.
