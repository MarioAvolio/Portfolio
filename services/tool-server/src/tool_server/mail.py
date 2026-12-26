"""send_email: checks the recipients, then queues the message in the outbox."""

from collections.abc import Awaitable, Callable

import asyncpg
import httpx
from platform_common.errors import ApiError
from platform_common.events import emit

Members = Callable[[str], Awaitable[list[str]]]
Outbox = Callable[[str, dict], Awaitable[str]]

MAX_RECIPIENTS = 10


def platform_members(base_url: str) -> Members:
    """Asks platform-api who is in the token owner's team."""

    async def members(token: str) -> list[str]:
        try:
            async with httpx.AsyncClient(base_url=base_url, timeout=10) as client:
                response = await client.get(
                    "/internal/team", headers={"Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError as exc:
            raise ApiError(503, "platform_unavailable", "Platform API unreachable.") from exc
        if response.status_code != 200:
            raise ApiError(403, "forbidden", "Caller has no team.")
        return response.json()["emails"]

    return members


def pg_outbox(pool: asyncpg.Pool) -> Outbox:
    async def queue(team_id: str, payload: dict) -> str:
        async with pool.acquire() as conn:
            return await emit(conn, "notification.email.requested", team_id, payload)

    return queue


async def send(
    outbox: Outbox, team_id: str, allowed: list[str], to: list[str], subject: str, body: str
) -> str:
    """Queues one message; any recipient outside the team refuses the whole call."""
    if not 0 < len(to) <= MAX_RECIPIENTS or not set(to) <= set(allowed):
        raise ValueError("Recipients must be members of your team.")
    # A line break in a header would be refused at delivery time, after we said "queued".
    subject = " ".join(subject.split())[:200]
    await outbox(team_id, {"to": sorted(set(to)), "subject": subject, "body": body[:5000]})
    return f"Email queued for {', '.join(sorted(set(to)))}."
