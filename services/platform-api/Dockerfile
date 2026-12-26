# Build context: repository root.
FROM python:3.12.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /bin/uv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app/services/platform-api
COPY libs/platform_common /app/libs/platform_common
COPY services/platform-api/pyproject.toml services/platform-api/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY services/platform-api/src ./src
RUN uv sync --frozen --no-dev
# The upload volume takes its ownership from the image that mounts it first.
RUN mkdir -p /data/blobs && chown nobody /data/blobs
USER nobody
CMD [".venv/bin/uvicorn", "platform_api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
