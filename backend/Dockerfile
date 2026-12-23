FROM ghcr.io/astral-sh/uv:0.12.19 AS uv
FROM python:3.12-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/tmp/uv-cache \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
ARG WITH_SEMANTIC=true
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    if [ "$WITH_SEMANTIC" = "true" ]; then uv sync --frozen --no-dev --no-install-project --extra semantic; else uv sync --frozen --no-dev --no-install-project; fi \
    && useradd --uid 10001 --create-home gateway
COPY scripts/bake_embedding.py ./scripts/bake_embedding.py
RUN if [ "$WITH_SEMANTIC" = "true" ]; then python scripts/bake_embedding.py; fi
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
COPY app ./app
COPY models.yaml ./models.yaml
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
USER gateway
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM base AS tests
USER root
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv uv sync --frozen --no-install-project
COPY tests ./tests
USER gateway
CMD ["python", "-u", "-m", "pytest", "-p", "no:cacheprovider"]

FROM base AS runtime
USER root
RUN sed -i 's|^URIs: http://|URIs: https://|' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o APT::Update::Error-Mode=any update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/local/bin/python -m pip uninstall --yes pip
USER gateway
