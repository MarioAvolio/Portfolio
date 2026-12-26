# Build context: repository root.
FROM python:3.12.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /bin/uv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app/services/tool-server
COPY libs/platform_common /app/libs/platform_common
COPY services/tool-server/pyproject.toml services/tool-server/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY services/tool-server/src ./src
RUN uv sync --frozen --no-dev
USER nobody
CMD [".venv/bin/uvicorn", "tool_server.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
