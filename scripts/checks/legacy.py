"""The three original services answer in demo mode, async jobs included."""

import time

import httpx

from checks.common import GATEWAY, expect, login

API = f"{GATEWAY}/gateway/api/v1/services"
JOBS = {
    "deep-research": {"query": "event driven retries"},
    "market-sentinel": {"product": "Orion", "competitors": ["Vega"]},
}


def run() -> None:
    headers = login("alice")

    def query(name: str, payload: dict) -> dict:
        reply = httpx.post(
            f"{API}/{name}/query", json=payload, headers=headers, timeout=60
        )
        expect(
            reply.status_code in (200, 202),
            f"{name} gave {reply.status_code}: {reply.text}",
        )
        return reply.json()["data"]

    answer = query("portfolio-assistant", {"question": "Which skills are listed?"})
    expect("[demo]" in answer["answer"], f"unexpected answer {answer}")

    for name, payload in JOBS.items():
        # The gateway's query route for these services submits an async job.
        job_id = query(name, payload)["job_id"]
        for _ in range(30):
            reply = httpx.get(
                f"{API}/{name}/jobs/{job_id}", headers=headers, timeout=30
            )
            job = reply.json()["data"]
            if job["status"] in ("done", "failed"):
                break
            time.sleep(1)
        expect(job["status"] == "done", f"{name} job ended as {job['status']}")
        expect("[demo]" in job["report"], f"{name} report is not the demo one")
