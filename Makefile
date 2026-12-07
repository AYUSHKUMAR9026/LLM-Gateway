.PHONY: up down migrate seed test lint typecheck format run-local benchmark test-docker

up:
	docker compose up --build --detach --wait

down:
	docker compose down

migrate:
	docker compose exec -T api alembic upgrade head

seed:
	docker compose exec -T api python -m app.cli seed

test:
	uv run --directory backend --frozen pytest

lint:
	uv run --directory backend --frozen ruff check . ../examples
	uv run --directory backend --frozen ruff format --check . ../examples

typecheck:
	uv run --directory backend --frozen mypy app tests scripts ../examples

format:
	uv run --directory backend --frozen ruff format . ../examples
	uv run --directory backend --frozen ruff check --fix . ../examples

run-local:
	uv run --directory backend --frozen uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log

test-docker:
	docker compose --profile test build tests
	docker compose --profile test run --rm tests

benchmark:
	docker compose --profile test run --rm --entrypoint /app/.venv/bin/python tests -m scripts.benchmark
