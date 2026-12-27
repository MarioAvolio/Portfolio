"""Reservation rules against a real Postgres (TEST_DB_DSN), skipped without one."""

import asyncio
import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import asyncpg
import pytest
from fastapi.testclient import TestClient
from platform_common.auth import Principal
from platform_common.blobstore import BlobStore
from platform_common.errors import ApiError
from platform_common.testing import create_database, drop_database

from platform_api.main import create_app
from platform_api.store import cost

ALICE = "00000000-0000-4000-8000-000000000001"
BOB = "00000000-0000-4000-8000-000000000002"
DSN = os.environ.get("TEST_DB_DSN", "")
needs_db = pytest.mark.skipif(not DSN, reason="TEST_DB_DSN not set")


class FakeVerifier:
    """Token "<sub>|<scope> <scope>" stands for a verified JWT."""

    def verify(self, token: str) -> Principal:
        if "|" not in token:
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
        sub, scopes = token.split("|", 1)
        return Principal(sub, frozenset(scopes.split()), token)


def headers(user: str = ALICE) -> dict[str, str]:
    return {"Authorization": "Bearer svc|ledger:write", "X-User-Token": f"{user}|chat:use"}


def body(key: str | None = None, tokens: int = 1000) -> dict:
    return {
        "idempotency_key": key or str(uuid.uuid4()),
        "model": "demo-small",
        "max_input_tokens": tokens,
        "max_output_tokens": tokens,
    }


async def run_sql(query: str, *args: object) -> list:
    conn = await asyncpg.connect(DSN)
    try:
        return await conn.fetch(query, *args)
    finally:
        await conn.close()


def sql(query: str, *args: object) -> list:
    return asyncio.run(run_sql(query, *args))


@pytest.fixture(autouse=True, scope="module")
def disposable_database() -> Iterator[None]:
    global DSN
    server = DSN
    if server:
        DSN = asyncio.run(create_database(server))
    yield
    if server:
        asyncio.run(drop_database(server, DSN))
        DSN = server


@needs_db
def test_tests_run_in_a_database_of_their_own() -> None:
    assert sql("SELECT current_database()")[0][0].startswith("disposable_")


@pytest.fixture
def client() -> Iterator[TestClient]:
    if DSN:
        sql("DROP SCHEMA IF EXISTS platform CASCADE")
        sql("CREATE SCHEMA platform")
    with TestClient(create_app(dsn=DSN, verifier=FakeVerifier())) as test_client:
        yield test_client


def reserve(client: TestClient, payload: dict, user: str = ALICE):
    return client.post("/internal/reservations", json=payload, headers=headers(user))


def counters() -> list[tuple]:
    rows = sql("SELECT scope, used, reserved FROM platform.counter ORDER BY scope, scope_id")
    return [tuple(r) for r in rows]


def test_cost_rounds_up_in_micro_units() -> None:
    assert cost(1, 0, 150_000, 600_000) == 1
    assert cost(1_000_000, 1_000_000, 150_000, 600_000) == 750_000
    assert cost(0, 0, 150_000, 600_000) == 0


@needs_db
def test_callers_are_checked(client: TestClient) -> None:
    assert client.post("/internal/reservations", json=body()).status_code == 401
    user_only = {"Authorization": f"Bearer {ALICE}|chat:use", "X-User-Token": f"{ALICE}|chat:use"}
    response = client.post("/internal/reservations", json=body(), headers=user_only)
    assert response.status_code == 403
    no_user = {"Authorization": "Bearer svc|ledger:write"}
    assert client.post("/internal/reservations", json=body(), headers=no_user).status_code == 401
    assert reserve(client, body(), user=str(uuid.uuid4())).status_code == 403
    me = client.get("/internal/whoami", headers={"Authorization": f"Bearer {ALICE}|chat:use"})
    assert me.json()["email"] == "alice@example.test"


@needs_db
def test_reserve_commit_writes_one_ledger_row(client: TestClient) -> None:
    payload = body()
    first = reserve(client, payload)
    assert first.status_code == 201
    assert reserve(client, payload).json()["reservation_id"] == first.json()["reservation_id"]
    assert reserve(client, body(payload["idempotency_key"], tokens=5)).status_code == 409
    url = f"/internal/reservations/{first.json()['reservation_id']}/commit"
    usage = {"input_tokens": 100, "output_tokens": 10}
    done = client.post(url, json=usage, headers=headers())
    assert done.json() == {"input_tokens": 100, "output_tokens": 10, "cost": 21}
    assert client.post(url, json=usage, headers=headers()).json() == done.json()
    assert counters() == [("bu", 21, 0), ("team", 21, 0), ("user", 21, 0)]
    assert len(sql("SELECT 1 FROM platform.ledger")) == 1


@needs_db
def test_user_budget_alert_crosses_once_per_month(client: TestClient) -> None:
    """Queue one user email at 80%, with a fresh threshold each month."""
    sql("UPDATE platform.budget_limit SET amount = 105 WHERE scope = 'user'")
    query = "SELECT type, team_id, payload FROM platform.outbox ORDER BY occurred_at"
    usage = {"input_tokens": 112, "output_tokens": 112}
    first = reserve(client, body(tokens=112))
    assert first.status_code == 201
    assert sql(query) == []
    url = f"/internal/reservations/{first.json()['reservation_id']}/commit"
    done = client.post(url, json=usage, headers=headers())
    assert done.status_code == 200
    assert done.json()["cost"] == 84
    rows = sql(query)
    assert [(row["type"], row["team_id"]) for row in rows] == [
        ("notification.email.requested", TEAM)
    ]
    assert json.loads(rows[0]["payload"]) == {
        "to": ["alice@example.test"],
        "subject": "Monthly budget alert",
        "body": "You have used at least 80% of your monthly budget.",
    }

    assert client.post(url, json=usage, headers=headers()).json() == done.json()
    assert sql(query) == rows
    held = reserve(client, body(tokens=1))
    assert held.status_code == 201
    url = f"/internal/reservations/{held.json()['reservation_id']}/release"
    assert client.post(url, headers=headers()).status_code == 204
    assert sql(query) == rows

    # Age the closed month so the next reservation creates fresh counters.
    sql("UPDATE platform.counter SET month = (month - interval '1 month')::date")
    sql("UPDATE platform.reservation SET month = (month - interval '1 month')::date")
    second = reserve(client, body(tokens=112))
    assert second.status_code == 201
    url = f"/internal/reservations/{second.json()['reservation_id']}/commit"
    assert client.post(url, json=usage, headers=headers()).json() == done.json()
    assert sql(query) == rows * 2


@needs_db
def test_release_frees_the_quota_and_blocks_commit(client: TestClient) -> None:
    rid = reserve(client, body()).json()["reservation_id"]
    url = f"/internal/reservations/{rid}"
    user_only = {"Authorization": f"Bearer {BOB}|chat:use"}
    assert client.post(f"{url}/release", headers=user_only).status_code == 403
    assert client.post(f"{url}/release", headers=headers()).status_code == 204
    assert client.post(f"{url}/release", headers=headers()).status_code == 204
    late = client.post(
        f"{url}/commit", json={"input_tokens": 1, "output_tokens": 1}, headers=headers()
    )
    assert late.status_code == 409
    assert counters() == [("bu", 0, 0), ("team", 0, 0), ("user", 0, 0)]


@needs_db
def test_overreported_usage_is_clamped_to_the_reservation(client: TestClient) -> None:
    held = reserve(client, body(tokens=10)).json()
    done = client.post(
        f"/internal/reservations/{held['reservation_id']}/commit",
        json={"input_tokens": 10**6, "output_tokens": 10**6},
        headers=headers(),
    ).json()
    assert done["cost"] == held["amount"]
    assert sql("SELECT action FROM platform.audit")[0]["action"] == "overrun"


@needs_db
def test_over_budget_is_429_and_leaves_no_trace(client: TestClient) -> None:
    sql("UPDATE platform.budget_limit SET amount = 100 WHERE scope = 'user'")
    response = reserve(client, body(tokens=1000))
    assert (response.status_code, response.json()["error"]["code"]) == (429, "budget_exceeded")
    assert all(reserved == 0 for _, _, reserved in counters())
    assert sql("SELECT 1 FROM platform.reservation") == []


@needs_db
def test_parallel_reserves_never_pass_the_limit(client: TestClient) -> None:
    amount = cost(1000, 1000, 150_000, 600_000)
    sql("UPDATE platform.budget_limit SET amount = $1 WHERE scope = 'team'", amount * 10)
    store = client.app.state.store  # type: ignore[attr-defined]

    async def hammer() -> int:
        async def one() -> int:
            try:
                await store.reserve(ALICE, str(uuid.uuid4()), "demo-small", 1000, 1000)
            except ApiError:
                return 0
            return 1

        return sum(await asyncio.gather(*(one() for _ in range(50))))

    assert client.portal is not None
    assert client.portal.call(hammer) == 10
    assert ("team", 0, amount * 10) in counters()


@needs_db
def test_settlement_uses_the_membership_held_at_reserve_time(client: TestClient) -> None:
    rid = reserve(client, body()).json()["reservation_id"]
    sql(
        "UPDATE platform.app_user SET team_id = $1 WHERE id = $2",
        uuid.UUID("00000000-0000-4000-9000-000000000002"),
        uuid.UUID(ALICE),
    )
    assert (
        client.post(f"/internal/reservations/{rid}/release", headers=headers()).status_code == 204
    )
    assert counters() == [("bu", 0, 0), ("team", 0, 0), ("user", 0, 0)]


def settle(client: TestClient, rid: str, action: str = "commit"):
    """Settles with the agent's own token only: the user's may have expired by now."""
    agent = {"Authorization": "Bearer svc|ledger:write"}
    usage = {"input_tokens": 1, "output_tokens": 1} if action == "commit" else None
    return client.post(f"/internal/reservations/{rid}/{action}", json=usage, headers=agent)


def overdue(rid: str) -> None:
    sql(
        "UPDATE platform.reservation SET expires_at = now() - interval '1s' WHERE id = $1",
        uuid.UUID(rid),
    )


@needs_db
def test_settlement_needs_no_user_token(client: TestClient) -> None:
    rid = reserve(client, body()).json()["reservation_id"]
    assert settle(client, rid).status_code == 200
    assert settle(client, str(uuid.uuid4())).status_code == 404


@needs_db
def test_expiry_consolidates_once_and_refuses_late_settlement(client: TestClient) -> None:
    held = reserve(client, body()).json()
    rid = held["reservation_id"]
    store = client.app.state.store  # type: ignore[attr-defined]
    overdue(rid)
    # Past the deadline nothing settles, even before the sweeper has run.
    late = settle(client, rid)
    assert (late.status_code, late.json()["error"]["code"]) == (409, "reservation_expired")
    assert client.portal is not None
    assert client.portal.call(store.sweep) == 1
    assert client.portal.call(store.sweep) == 0
    assert settle(client, rid).status_code == 409
    assert settle(client, rid, "release").status_code == 409
    row = sql("SELECT cost, estimated FROM platform.ledger")
    assert [tuple(r) for r in row] == [(held["amount"], True)]
    assert counters() == [(s, held["amount"], 0) for s in ("bu", "team", "user")]


@needs_db
def test_concurrent_settlement_has_one_winner(client: TestClient) -> None:
    held = [reserve(client, body()).json() for _ in range(10)]
    store = client.app.state.store  # type: ignore[attr-defined]

    async def race() -> None:
        calls = [store.commit(h["reservation_id"], 1, 1) for h in held]
        calls += [store.release(h["reservation_id"]) for h in held]
        await asyncio.gather(*calls, return_exceptions=True)

    assert client.portal is not None
    client.portal.call(race)
    assert all(reserved == 0 for _, _, reserved in counters())
    spent = sql("SELECT coalesce(sum(cost), 0) AS c FROM platform.ledger")[0]["c"]
    assert {used for _, used, _ in counters()} == {spent}


ADMIN = {"Authorization": f"Bearer {ALICE}|admin:limits"}
READER = {"Authorization": f"Bearer {ALICE}|usage:read"}
TEAM = "00000000-0000-4000-9000-000000000001"


@needs_db
def test_usage_reports_cost_as_tokens_times_price(client: TestClient) -> None:
    rid = reserve(client, body()).json()["reservation_id"]
    settle(client, rid)
    settle(client, rid)  # a retry is counted once
    report = client.get("/api/usage/me", headers=READER).json()
    assert report["models"] == [
        {
            "model": "demo-small",
            "requests": 1,
            "input_tokens": 1,
            "output_tokens": 1,
            "cost": cost(1, 1, 150_000, 600_000),
            "estimated": 0,
        }
    ]
    assert report["budget"] == {"limit": 5_000_000, "used": 1, "reserved": 0}
    chat_only = {"Authorization": f"Bearer {ALICE}|chat:use"}
    assert client.get("/api/usage/me", headers=chat_only).status_code == 403


@needs_db
def test_admin_changes_limits_but_not_below_usage(client: TestClient) -> None:
    assert client.get("/api/admin/limits", headers=READER).status_code == 403
    assert client.get("/api/admin/models", headers=ADMIN).json()[0]["id"] == "demo-large"
    amount = reserve(client, body()).json()["amount"]
    change = {"scope": "team", "scope_id": TEAM, "amount": amount - 1}
    low = client.put("/api/admin/limits", json=change, headers=ADMIN)
    assert (low.status_code, low.json()["error"]["code"]) == (409, "limit_below_usage")
    ok = client.put("/api/admin/limits", json=change | {"amount": amount}, headers=ADMIN)
    assert ok.status_code == 204
    assert reserve(client, body()).status_code == 429
    rows = client.get("/api/admin/limits", headers=ADMIN).json()
    team = next(r for r in rows if r["scope_id"] == TEAM)
    assert (team["name"], team["amount"], team["reserved"]) == ("Orion", amount, amount)
    assert sql("SELECT action FROM platform.audit")[0]["action"] == "limit_changed"
    missing = change | {"scope_id": str(uuid.uuid4())}
    assert client.put("/api/admin/limits", json=missing, headers=ADMIN).status_code == 404


@needs_db
def test_upload_stores_the_file_and_queues_ingestion_once(tmp_path: Path) -> None:
    sql("DROP SCHEMA IF EXISTS platform CASCADE")
    sql("CREATE SCHEMA platform")
    blobs = BlobStore(str(tmp_path))
    app = create_app(dsn=DSN, verifier=FakeVerifier(), blobs=blobs)
    writer = {"Authorization": f"Bearer {ALICE}|docs:write"}
    with TestClient(app) as client:
        document = {"name": "notes.md", "content": "[[Atlas]] notes"}
        assert client.post("/api/documents", json=document, headers=READER).status_code == 403
        traversal = document | {"name": "../x.md"}
        assert client.post("/api/documents", json=traversal, headers=writer).status_code == 422
        big = document | {"content": "\u00e8" * 600_000}
        assert client.post("/api/documents", json=big, headers=writer).status_code == 413
        assert list(tmp_path.iterdir()) == []
        reply = client.post("/api/documents", json=document, headers=writer)
        assert (reply.status_code, reply.json()) == (202, {"doc_id": "notes"})
    rows = sql("SELECT type, team_id, payload FROM platform.outbox")
    assert [(r["type"], r["team_id"]) for r in rows] == [("document.ingest.requested", TEAM)]
    key = json.loads(rows[0]["payload"])["blob_key"]
    assert blobs.get(key) == b"[[Atlas]] notes"


@needs_db
def test_team_lists_only_the_callers_colleagues(client: TestClient) -> None:
    reply = client.get("/internal/team", headers={"Authorization": f"Bearer {BOB}|chat:use"})
    assert reply.json() == {"emails": ["bob@example.test"]}
    assert client.get("/internal/team", headers=READER).status_code == 403
