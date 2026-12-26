# Self-service onboarding

Visit the public website at `/welcome`, choose Create workspace, and enter your
name, email, password and workspace name. Email verification requires a single-use
token. Sign in at `/customer-login` after verification. Registration must be
enabled by the deployment administrator through `CUSTOMER_REGISTRATION_ENABLED`.
No approval is needed for an individual registration.

```mermaid
sequenceDiagram
  Customer->>Gateway: Register
  Gateway->>PostgreSQL: Create identity, BYOK tenant, owner membership, audit and token hash
  PostgreSQL-->>Gateway: Commit transaction
  Gateway->>Email: Deliver verification token
  Customer->>Gateway: Verify token
  Gateway->>PostgreSQL: Consume token and mark email verified
```

In the customer dashboard:

1. Connect a provider credential on Provider connections.
2. Select Test connection and check verification status and available models.
3. Open Models and optimization, enable suitable models and save settings.
4. Open Gateway API keys, generate a key and copy the one-time value.
5. Open the playground, select an enabled model and confirm provider usage.
6. Open Integration for SDK and command-line examples.
7. Review usage and request history.

The provider API key belongs to your account with Gemini, Groq or OpenAI.
The gateway API key authenticates your application to your own gateway
workspace. Your provider charges your own provider account under its plan.
Gateway cost estimates use configured model prices and token usage.

For a private deployment, leave public registration disabled. Production
registration requires SMTP and HTTPS. Development deployments may use a
dedicated email directory outside source control. See [demo guide](demo-guide.md)
for the isolated mock configuration.
