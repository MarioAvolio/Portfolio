# Build context: repository root.
FROM python:3.12.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /bin/uv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app/services/worker
COPY libs/platform_common /app/libs/platform_common
COPY services/worker/pyproject.toml services/worker/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY services/worker/src ./src
RUN uv sync --frozen --no-dev
# The upload volume takes its ownership from the image that mounts it first.
RUN mkdir -p /data/blobs && chown nobody /data/blobs
USER nobody
CMD [".venv/bin/python", "-m", "worker.main"]
