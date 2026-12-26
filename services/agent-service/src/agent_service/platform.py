"""Calls to platform-api: the only place budgets are decided."""

import time
from typing import Any

import httpx
from platform_common.errors import ApiError


class PlatformClient:
    """Authenticates as agent-service and passes the user's token along."""

    def __init__(
        self,
        base_url: str,
        token_url: str,
        client_id: str,
        client_secret: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token_url = token_url
        self._credentials = {"client_id": client_id, "client_secret": client_secret}
        self._http = httpx.AsyncClient(base_url=base_url, timeout=10, transport=transport)
        self._token, self._expires = "", 0.0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _service_token(self) -> str:
        if time.monotonic() >= self._expires:
            response = await self._http.post(
                self._token_url, data={"grant_type": "client_credentials", **self._credentials}
            )
            response.raise_for_status()
            data = response.json()
            self._token = data["access_token"]
            self._expires = time.monotonic() + data["expires_in"] - 30
        return self._token

    async def _post(self, path: str, user_token: str, body: dict | None = None) -> httpx.Response:
        try:
            headers = {
                "Authorization": f"Bearer {await self._service_token()}",
                "X-User-Token": user_token,
            }
            response = await self._http.post(path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ApiError(503, "service_unavailable", "Platform API unreachable.") from exc
        if response.status_code >= 500:
            raise ApiError(503, "service_unavailable", "Platform API failed.")
        if response.status_code >= 400:
            error = response.json().get("error", {})
            raise ApiError(
                response.status_code,
                error.get("code", "platform_error"),
                error.get("message", "Request refused."),
            )
        return response

    async def reserve(self, user_token: str, body: dict[str, Any]) -> dict[str, Any]:
        return (await self._post("/internal/reservations", user_token, body)).json()

    async def commit(
        self, user_token: str, reservation_id: str, input_tokens: int, output_tokens: int
    ) -> dict[str, int]:
        body = {"input_tokens": input_tokens, "output_tokens": output_tokens}
        path = f"/internal/reservations/{reservation_id}/commit"
        return (await self._post(path, user_token, body)).json()

    async def release(self, user_token: str, reservation_id: str) -> None:
        await self._post(f"/internal/reservations/{reservation_id}/release", user_token)
