"""An upload is searchable by vector and by graph, for its team only. Host only."""

import importlib.util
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
print(asyncio.run(tools.call("search_documents", {"query": sys.argv[1]}, sys.stdin.read())))
"""


def load_embed():
    """The platform's own embedding, to choose words that do not collide in its hash buckets."""
    path = ROOT / "libs/platform_common/src/platform_common/embeddings.py"
    spec = importlib.util.spec_from_file_location("embeddings", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.embed


def search(query: str, user: str) -> dict[str, str]:
    """doc_id -> how it was found."""
    token = login(user)["Authorization"].split()[1]
    command = [
        "docker",
        "compose",
        "--env-file",
        ".env.example",
        "exec",
        "-T",
        "agent-service",
    ]
    command += [".venv/bin/python", "-c", SEARCH, query]
    # The token goes over stdin: a failed run reports its arguments.
    out = subprocess.run(
        command, cwd=ROOT, check=True, capture_output=True, text=True, input=token
    ).stdout
    return {hit["doc_id"]: hit["via"] for hit in json.loads(out)}


def run() -> None:
    embed = load_embed()

    def similarity(left: str, right: str) -> float:
        return sum(a * b for a, b in zip(embed(left), embed(right), strict=True))

    # A hashed bag of words can collide, which would make the graph-only document a vector hit.
    while True:
        run_id = uuid.uuid4().hex[:8]
        project, part = f"atlas{run_id}", f"beacon{run_id}"
        documents = {
            f"plan-{run_id}": f"[[{project}]] rollout depends on [[{part}]].",
            f"ops-{run_id}": f"[[{part}]] restarts happen on Fridays.",
            f"digest-{run_id}": f"Weekly summary{run_id} for everyone.",
        }
        query = f"{project} summary{run_id}"
        if similarity(query, documents[f"ops-{run_id}"]) == 0:
            break
    for name, content in documents.items():
        reply = httpx.post(
            f"{GATEWAY}/api/documents",
            json={"name": f"{name}.md", "content": content},
            headers=login("alice"),
            timeout=30,
        )
        expect(
            reply.status_code == 202, f"upload gave {reply.status_code}: {reply.text}"
        )
    for _ in range(20):
        hits = search(query, "alice")
        if set(documents) <= set(hits):
            break
        time.sleep(1)
    print(f"  hits={hits}")
    expect(hits.get(f"ops-{run_id}") == "graph", "no hit came from the graph alone")
    expect(
        hits.get(f"digest-{run_id}") == "vector", "no hit came from the vectors alone"
    )
    expect(
        not set(documents) & set(search(query, "bob")), "another team sees the upload"
    )
