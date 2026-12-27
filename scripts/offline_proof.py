"""Clean clone, no egress, lite and full: one team turn each, with peak memory.

uv run --directory scripts python offline_proof.py [--profile lite|full]

Stop the development stack first: the proof uses its own compose project.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "portfolio-proof"
ENV_FILES = {"lite": ".env.lite.example", "full": ".env.example"}
APPS = (
    "gateway",
    "agent-service",
    "researcher",
    "knowledge",
    "reviewer",
    "tool-server",
)

# Internal networks publish no port, so the turn starts inside the gateway container.
TURN = """
import httpx
data = {"grant_type": "password", "client_id": "demo-cli", "username": "alice",
        "password": "demo-password"}
url = "http://keycloak:8080/realms/demo/protocol/openid-connect/token"
token = httpx.post(url, data=data, headers={"Host": "127.0.0.1:8080"}, timeout=60)
auth = {"Authorization": "Bearer " + token.raise_for_status().json()["access_token"]}
body = {"message": "What is on the release checklist?"}
reply = httpx.post("http://127.0.0.1:8000/api/chat", json=body, headers=auth, timeout=90)
data = reply.raise_for_status().json()
ok = data["outcome"] == "answered"
print(data["outcome"] if ok else f"{data['outcome']} {data['trail']}")
"""

# Exit status 0 means the container could not reach the outside.
PROBE = """
import socket, sys
try:
    socket.create_connection(("1.1.1.1", 443), timeout=3)
except OSError:
    sys.exit(0)
sys.exit(1)
"""


def run(*args: str, cwd: Path | None = None, stdin: str | None = None) -> str:
    env = os.environ | {"OFFLINE": "true"}
    done = subprocess.run(
        args,
        check=False,
        cwd=cwd,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if done.returncode:
        raise RuntimeError(f"{' '.join(args)}\n{done.stderr[-2000:]}")
    return done.stdout


def used_mib() -> dict[str, float]:
    """Current memory per container of the proof project."""
    names = run(
        "docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}"
    )
    rows = run(
        "docker", "stats", "--no-stream", "--format", "{{json .}}", *names.split()
    )
    scale = {"KiB": 1 / 1024, "MiB": 1.0, "GiB": 1024.0}
    used = {}
    for row in map(json.loads, rows.splitlines()):
        text = row["MemUsage"].split("/")[0].strip()
        used[row["Name"]] = float(text[:-3]) * scale[text[-3:]]
    return used


def prove(clone: Path, profile: str) -> None:
    compose = ["docker", "compose", "-p", PROJECT, "--env-file", ENV_FILES[profile]]
    python = [*compose, "exec", "-T"]
    peak: dict[str, float] = {}
    total = 0.0
    done = threading.Event()

    def watch() -> None:
        nonlocal total
        while not done.is_set():
            now = used_mib()
            total = max(total, sum(now.values()))
            for name, mib in now.items():
                peak[name] = max(peak.get(name, 0.0), mib)

    try:
        run(*compose, "up", "-d", "--build", "--wait", cwd=clone)
        for app in APPS:
            run(*python, app, ".venv/bin/python", "-", cwd=clone, stdin=PROBE)
        print(f"[{profile}] no egress from {len(APPS)} application containers")
        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            outcomes = []
            for _ in range(3):
                reply = run(
                    *python, "gateway", ".venv/bin/python", "-", cwd=clone, stdin=TURN
                )
                outcomes.append(reply.strip())
        finally:
            done.set()
            watcher.join()
        print(f"[{profile}] outcomes of three turns: {outcomes}")
        for name, mib in sorted(peak.items(), key=lambda item: -item[1]):
            print(f"[{profile}]   {name}: {mib:.0f} MiB")
        print(
            f"[{profile}] peak total during a turn: {total / 1024:.2f} GiB, {len(peak)} containers"
        )
        if any(outcome != "answered" for outcome in outcomes):
            raise RuntimeError(f"{profile}: the team turn did not answer")
    finally:
        run(*compose, "down", "-v", "--remove-orphans", cwd=clone)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=list(ENV_FILES))
    only = parser.parse_args().profile
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        clone = Path(folder) / "clone"
        run("git", "clone", "--quiet", "--no-local", str(ROOT), str(clone))
        for profile in [only] if only else list(ENV_FILES):
            prove(clone, profile)
    print("PASS offline proof")
    return 0


if __name__ == "__main__":
    sys.exit(main())
