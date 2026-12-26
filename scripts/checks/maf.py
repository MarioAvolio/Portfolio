"""The same email checks through the Agent Framework engine."""

from checks import agent


def run() -> None:
    agent.run("maf")
