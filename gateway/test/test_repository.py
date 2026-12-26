"""Checks on files around the services: CI, readme, realm and the smoke runner."""

import importlib
import json
import re
import runpy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


def read(name: str) -> str:
    return (ROOT / name).read_text("utf-8")


def test_ci_brings_up_the_stack_and_runs_the_smoke_checks() -> None:
    workflow = read(".github/workflows/ci.yml")
    assert "docker compose --env-file .env.example up -d --build --wait" in workflow
    assert "smoke.py" in workflow


def test_every_documented_compose_command_names_an_env_file() -> None:
    commands = re.findall(r"^\s*docker compose .*\bup\b.*$", read("readme.md"), re.MULTILINE)
    assert commands and all("--env-file" in command for command in commands), commands


def test_readme_shows_the_platform_services_and_both_memory_figures() -> None:
    readme = read("readme.md")
    diagram = readme.split("## Architecture")[1].split("## Services")[0]
    for service in ("agent-service", "platform-api", "tool-server", "worker", "Keycloak"):
        assert service in diagram, service
    for profile in ("Lite", "Full"):
        assert re.search(rf"\| {profile} \|[^\n]*GiB", readme), profile


def test_keycloak_allows_the_return_from_logout() -> None:
    clients = json.loads(read("deploy/keycloak/realm.json"))["clients"]
    demo = next(c for c in clients if c["clientId"] == "demo-cli")
    assert demo["attributes"]["post.logout.redirect.uris"] == "+"


def test_the_rate_limit_check_runs_last(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []
    real = importlib.import_module

    class Check:
        def __init__(self, name: str) -> None:
            self.name = name

        def run(self) -> None:
            ran.append(self.name)

    def fake(name: str, package: str | None = None) -> object:
        return Check(name) if name.startswith("checks.") else real(name, package)

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    monkeypatch.setattr(importlib, "import_module", fake)
    monkeypatch.setattr(sys, "argv", ["smoke.py"])
    with pytest.raises(SystemExit):
        runpy.run_path(str(ROOT / "scripts" / "smoke.py"), run_name="__main__")
    assert ran[-1] == "checks.limits", ran


def test_the_down_check_restarts_only_the_service_it_stopped() -> None:
    restart = re.search(r'compose\("up",[^)]*\)', read("scripts/checks/down.py"))
    assert restart and "--no-deps" in restart[0] and "--no-recreate" in restart[0]
