"""Usage is visible to its owner and limits can only be changed by an admin."""

import httpx

from checks.common import GATEWAY, expect, login


def run() -> None:
    alice, admin = login("alice"), login("admin")

    def get(path: str, headers: dict[str, str]) -> httpx.Response:
        return httpx.get(f"{GATEWAY}{path}", headers=headers, timeout=30)

    def put(limit: dict, amount: int, headers: dict[str, str]) -> httpx.Response:
        body = {
            "scope": limit["scope"],
            "scope_id": limit["scope_id"],
            "amount": amount,
        }
        return httpx.put(
            f"{GATEWAY}/api/admin/limits", json=body, headers=headers, timeout=30
        )

    mine = get("/api/usage/me", alice).json()
    print(f"  budget={mine['budget']} models={len(mine['models'])}")
    expect(
        get("/api/admin/limits", alice).status_code == 403,
        "a non-admin read the limits",
    )
    limits = get("/api/admin/limits", admin).json()
    bob = next(row for row in limits if row["name"] == "bob@example.test")
    spent = bob["used"] + bob["reserved"]
    try:
        expect(
            put(bob, spent, admin).status_code == 204,
            "the admin could not lower a limit",
        )
        chat = httpx.post(
            f"{GATEWAY}/api/chat",
            json={"message": "hi"},
            headers=login("bob"),
            timeout=90,
        )
        expect(chat.status_code == 429, f"over budget gave {chat.status_code}")
        expect(chat.json()["error"]["code"] == "budget_exceeded", chat.text)
    finally:
        put(bob, bob["amount"], admin)
