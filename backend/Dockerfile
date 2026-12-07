FROM ghcr.io/astral-sh/uv:0.12.19 AS uv
FROM python:3.12-slim-bookworm AS base

COPY --from=uv /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/tmp/uv-cache \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project \
    && useradd --uid 10001 --create-home gateway
COPY app ./app
COPY models.yaml ./models.yaml
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
USER gateway
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM base AS tests
USER root
RUN uv sync --frozen --no-install-project
COPY tests ./tests
USER gateway
CMD ["python", "-u", "-m", "pytest", "-p", "no:cacheprovider"]

FROM base AS runtime
