# syntax=docker/dockerfile:1
# The default image runs demo mode. For the real AI stack:
#   docker build --build-arg UV_EXTRAS="--extra ai" .
FROM python:3.12.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /bin/uv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy
ARG UV_EXTRAS=""
WORKDIR /app
COPY pyproject.toml uv.lock readme.md ./
RUN uv sync --frozen --no-dev --no-install-project $UV_EXTRAS
COPY src ./src
COPY assets ./assets
RUN uv sync --frozen --no-dev $UV_EXTRAS
EXPOSE 5001
CMD [".venv/bin/uvicorn", "portfolio_assistant.__main__:get_app", "--factory", "--host", "0.0.0.0", "--port", "5001"]
