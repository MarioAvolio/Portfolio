"""One error body for every new service: {"error": {code, message, request_id}}."""

import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse


class ApiError(Exception):
    """An error that maps to a status code and a stable machine-readable code."""

    def __init__(
        self, status: int, code: str, message: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.headers = headers


def error_response(request: Request, status: int, code: str, message: str) -> JSONResponse:
    """Builds the shared error body."""
    request_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())
    body = {"error": {"code": code, "message": message, "request_id": request_id}}
    return JSONResponse(body, status_code=status)


def handle_api_errors(app: FastAPI) -> None:
    """Renders ApiError with the shared body."""

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        response = error_response(request, exc.status, exc.code, exc.message)
        response.headers.update(exc.headers or {})
        return response


def install_error_handlers(app: FastAPI) -> None:
    """Adds the request id middleware and the ApiError handler."""
    handle_api_errors(app)

    @app.middleware("http")
    async def _request_id(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response
