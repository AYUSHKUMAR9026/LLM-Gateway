"""Run from repository root: uv run --directory backend python ../examples/openai_client_demo.py."""

import os

from openai import OpenAI


def main() -> None:
    # The SDK is a dev/example dependency only. Adapters use httpx, never this client.
    with OpenAI(
        base_url=os.getenv("GATEWAY_BASE_URL", "http://localhost:8000/v1"),
        api_key=os.environ["GATEWAY_TENANT_KEY"],
    ) as client:
        model = os.getenv("GATEWAY_MODEL", "mock-echo")
        response = client.chat.completions.create(
            model=model, messages=[{"role": "user", "content": "Hello gateway"}]
        )
        print(response.choices[0].message.content)
        with client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "Hello gateway"}],
            stream=True,
        ) as stream:
            for chunk in stream:
                if chunk.choices:
                    print(chunk.choices[0].delta.content or "", end="", flush=True)
        print()


if __name__ == "__main__":
    main()
