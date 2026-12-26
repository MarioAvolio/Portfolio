"""An upload is searchable by vector and by graph, for its team only. Host only."""

import json
import subprocess
import time
import uuid
from pathlib import Path

import httpx

from checks.common import GATEWAY, expect, login

ROOT = Path(__file__).resolve().parents[2]

# Run inside agent-service: the tool server is not published.
SEARCH = """
import asyncio, sys
from agent_service.tools import McpTools
tools = McpTools("http://tool-server:8000/mcp")
print(asyncio.run(tools.call("search_documents", {"query": sys.argv[1]}, sys.argv[2])))
"""


def search(query: str, user: str) -> dict[str, str]:
    """doc_id -> how it was found."""
    token = login(user)["Authorization"].split()[1]
    command = ["docker", "compose", "--env-file", ".env.example", "exec", "-T", "agent-service"]
    command += [".venv/bin/python", "-c", SEARCH, query, token]
    out = subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return {hit["doc_id"]: hit["via"] for hit in json.loads(out)}


def run() -> None:
    run_id = uuid.uuid4().hex[:8]
    project, part = f"atlas{run_id}", f"beacon{run_id}"
    documents = {
        f"plan-{run_id}": f"[[{project}]] rollout depends on [[{part}]].",
        f"ops-{run_id}": f"[[{part}]] restarts happen on Fridays.",
        f"digest-{run_id}": f"Weekly summary{run_id} for everyone.",
    }
    for name, content in documents.items():
        reply = httpx.post(
            f"{GATEWAY}/api/documents",
            json={"name": f"{name}.md", "content": content},
            headers=login("alice"),
            timeout=30,
        )
        expect(reply.status_code == 202, f"upload gave {reply.status_code}: {reply.text}")
    query = f"{project} summary{run_id}"
    for _ in range(20):
        hits = search(query, "alice")
        if set(documents) <= set(hits):
            break
        time.sleep(1)
    print(f"  hits={hits}")
    expect(hits.get(f"ops-{run_id}") == "graph", "no hit came from the graph alone")
    expect(hits.get(f"digest-{run_id}") == "vector", "no hit came from the vectors alone")
    expect(not set(documents) & set(search(query, "bob")), "another team sees the upload")
