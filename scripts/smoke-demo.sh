#!/usr/bin/env bash
set -euo pipefail

compose=(docker compose -p "${GATEWAY_DEMO_PROJECT:-gateway-demo}"
  --env-file .env.demo -f docker-compose.yml -f compose.demo.yml)
export MSYS_NO_PATHCONV=1
export GATEWAY_ADMIN_TOKEN
GATEWAY_ADMIN_TOKEN=$("${compose[@]}" exec -T api python -c 'import sys; from app.core.config import Settings; sys.stdout.write(Settings().admin_token.get_secret_value())')
"${compose[@]}" --profile test run --build --rm -T --no-deps \
  -e GATEWAY_ADMIN_TOKEN -e GATEWAY_URL=http://api:8000 -e DASHBOARD_URL=http://dashboard:3100 \
  --entrypoint /app/.venv/bin/python tests /examples/mock_demo.py "${1:-smoke}"
