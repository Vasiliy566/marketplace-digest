FROM ghcr.io/astral-sh/uv:0.6.14-python3.12-bookworm-slim AS builder

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml README.md ./
RUN uv sync --no-dev --no-install-project

COPY src/ ./src/
COPY prompts/ ./prompts/
COPY data/ ./data/
RUN uv sync --no-dev --no-editable

FROM python:3.12-slim-bookworm AS runtime

WORKDIR /app
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home app \
    && mkdir -p /app/state \
    && chown -R app:app /app

COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --from=builder --chown=app:app /app/prompts /app/prompts
COPY --from=builder --chown=app:app /app/data /app/data

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER app
ENTRYPOINT ["marketplace-digest"]
CMD ["--input", "data/marketplace_sales.csv", "--dry-run"]
