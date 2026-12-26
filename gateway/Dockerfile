# syntax=docker/dockerfile:1
# Build context: repository root.
FROM python:3.12.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /bin/uv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app/gateway
COPY libs/platform_common /app/libs/platform_common
COPY gateway/pyproject.toml gateway/uv.lock gateway/readme.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY gateway/src ./src
RUN uv sync --frozen --no-dev
USER nobody
EXPOSE 8000
CMD [".venv/bin/uvicorn", "gateway.__main__:get_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
