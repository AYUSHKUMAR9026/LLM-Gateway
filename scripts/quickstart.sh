#!/usr/bin/env bash
set -euo pipefail

export WITH_SEMANTIC=false
compose=(docker compose -p "${GATEWAY_DEMO_PROJECT:-gateway-demo}"
  --env-file .env.demo -f docker-compose.yml -f compose.demo.yml)
"${compose[@]}" up -d --wait postgres redis redis-cache
"${compose[@]}" --profile dashboard build api dashboard
"${compose[@]}" run --rm -T --no-deps api alembic upgrade head
"${compose[@]}" --profile dashboard up -d --wait api dashboard
