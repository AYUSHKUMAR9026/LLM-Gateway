.PHONY: up down test lint typecheck format run-local

up:
	docker compose up --build --detach --wait

down:
	docker compose down

test:
	uv run --directory backend --frozen pytest

lint:
	uv run --directory backend --frozen ruff check . ../examples
	uv run --directory backend --frozen ruff format --check . ../examples

typecheck:
	uv run --directory backend --frozen mypy app tests ../examples

format:
	uv run --directory backend --frozen ruff check --fix . ../examples
	uv run --directory backend --frozen ruff format . ../examples

run-local:
	uv run --directory backend --frozen uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log
