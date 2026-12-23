# Design comparison

This comparison covers public documentation and the gateway's documented design. It includes no comparative execution or performance measurements.

| Project | Documented design | LLM Gateway design difference |
| --- | --- | --- |
| LiteLLM Proxy | Documents virtual keys with model access and spend controls, plus router retries and fallback. [Virtual keys](https://docs.litellm.ai/docs/proxy/virtual_keys) · [Router reliability](https://docs.litellm.ai/docs/proxy/reliability) | LLM Gateway documents tenant-scoped reserve-then-settle admission and ships a deterministic mock walk-through. Equivalence of reservation accounting is not verified. |
| Portkey AI Gateway | Documents reusable routing configs with retries, balancing and fallback, and simple and semantic response caching. [Gateway configs](https://portkey.ai/docs/aigw/product/ai-gateway/configs) · [Caching](https://portkey.ai/docs/aigw/product/ai-gateway/cache-simple-and-semantic) | LLM Gateway's exact cache uses tenant, model and tag generations. Its optional semantic path uses local embeddings and remains experimental. Equivalence of invalidation guarantees and feature availability across Portkey editions are not verified. |
| RouteLLM | Documents learned routing between a configured stronger and weaker model, the router threshold, and an OpenAI-compatible server. [RouteLLM documentation](https://github.com/lm-sys/RouteLLM/blob/main/README.md) | LLM Gateway starts with tenant policy and deterministic tier rules, offers experimental ML routing, and can run post-response checks on eligible calls before cascading. Operational controls in RouteLLM were not verified. |

See the [architecture decisions](adr/) for the local design and the [evidence index](evidence-index.md) for evaluation scope.
