# Build context: repository root.
FROM python:3.12.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /bin/uv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app/services/reviewer
COPY libs/platform_common /app/libs/platform_common
COPY services/reviewer/pyproject.toml services/reviewer/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY services/reviewer/src ./src
RUN uv sync --frozen --no-dev
# The frameworks write caches under HOME, which nobody does not have.
ENV HOME=/tmp
USER nobody
CMD [".venv/bin/uvicorn", "reviewer.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
