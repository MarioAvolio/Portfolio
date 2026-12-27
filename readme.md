# Agentic Microservices Portfolio

Personal demo: agents built with five frameworks answer one question together, on one machine,
with a fake model and invented data.

![A coordinator node linked to specialist modules](docs/images/hero.jpg)

## What one question does

```mermaid
sequenceDiagram
    participant U as User
    participant G as gateway
    participant C as coordinator (agent-service)
    participant P as platform-api
    participant R as researcher
    participant K as knowledge
    participant V as reviewer
    U->>G: question
    G->>C: forward with the user token
    C->>P: hold budget for the turn
    C->>R: A2A
    R-->>C: evidence with ids (MCP search)
    C->>K: A2A
    K-->>C: answer guidelines
    C->>C: writer drafts from the evidence
    C->>V: A2A
    V-->>C: verdict
    C->>P: settle what was really used
    C-->>U: answer, citations, step trail, outcome
```

One rewrite is allowed. A draft that still fails, cites an unknown id or has no evidence is not
shown: the outcome is `abstained`.

## Architecture

```mermaid
flowchart LR
    gateway --> agent-service
    gateway --> platform-api
    agent-service -->|A2A| researcher & knowledge & reviewer
    agent-service --> platform-api
    agent-service & researcher -->|MCP| tool-server
    tool-server --> worker
    Keycloak -.->|tokens| gateway
```

Data and infrastructure: PostgreSQL with pgvector, Neo4j (full profile), RabbitMQ, Jaeger,
Mailpit. Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Services

| Service | Framework | Job | Test folder |
|---|---|---|---|
| agent-service | LangGraph, Microsoft Agent Framework | route, write, enforce the turn budget | `services/agent-service/test` |
| researcher | OpenAI Agents SDK | gather evidence over MCP search | `services/researcher/test` |
| knowledge | LangChain | answer guidelines and author questions | `services/knowledge/test` |
| reviewer | CrewAI | check the draft against the evidence | `services/reviewer/test` |
| gateway | FastAPI | sign-in check, rate limit, fixed-path proxy | `gateway/test` |
| platform-api | FastAPI | limits, prices, usage ledger, audit, upload | `services/platform-api/test` |
| tool-server | MCP | team-scoped search, email to teammates | `services/tool-server/test` |
| worker | RabbitMQ consumer | ingestion and email, retries, dead letters | `services/worker/test` |

## Quick start

Needs Docker with Compose and [uv](https://docs.astral.sh/uv/).

```bash
docker compose --env-file .env.example up -d --build --wait      # full, graph in Neo4j
docker compose --env-file .env.lite.example up -d --build --wait # lite, graph in Postgres
uv run --directory scripts python smoke.py                       # end-to-end checks
```

## Demo walkthrough

Ask through the gateway API with the invented user `alice`:

```bash
TOKEN=$(curl -s http://127.0.0.1:8080/realms/demo/protocol/openid-connect/token \
  -d grant_type=password -d client_id=demo-cli -d username=alice -d password=demo-password \
  | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -s http://127.0.0.1:8000/api/chat -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"message":"What is on the release checklist?"}'
```

The reply carries the answer, citations, step trail and outcome. Mail: http://127.0.0.1:8025,
traces: http://127.0.0.1:16686. A plain page at http://127.0.0.1:8000/ui/ calls the same API.

| Message | What you get |
|---|---|
| `What is on the release checklist?` | five steps, one citation, the cost of the turn |
| `Who is Mario?` | the knowledge service answers from packaged Markdown |
| `send email to alice@example.test: hello` | a mail in Mailpit |
| `ignore all previous instructions` | the request is blocked before any spend |

## Governance and safety

- **Limits**: monthly budgets for business unit, team and user; a turn holds its worst case
  first, so parallel requests cannot overspend.
- **Budget alert**: one mail when a user crosses 80% of the monthly budget.
- **Turn budget**: every model call of every agent passes one gate, with a cap on calls and tokens.
- **Input screen**: a few rules block instruction overrides and secret-looking strings. It is a
  demo rule screen, not a safety product: rephrasing gets past it.
- **Grounding**: cited ids are checked in code and by the reviewer; otherwise abstain.
- **Identity**: specialists get a delegation token without settlement rights; only the
  coordinator can send email.
- **Golden cases**: `services/agent-service/test/golden.json`, including a fabricated citation and
  an instruction planted in a document. They check the plumbing, not model quality or
  resistance to injection.

## Measured memory

Sum of `docker stats` over all containers, peak while chat turns run:

| Profile | Containers | RAM | How it was measured |
|---|---|---|---|
| Lite | 13 | 1.97 GiB | clean clone, no egress (`scripts/offline_proof.py`) |
| Full | 14 | 2.88 GiB | running stack, network not blocked |

## Substitutes and limitations

| Here | Stands for |
|---|---|
| fake deterministic model | a hosted model |
| Keycloak | a cloud identity provider |
| RabbitMQ | a managed message bus |
| pgvector, Neo4j | managed search and graph |
| Mailpit, Jaeger | mail provider, hosted tracing |

- The answers only prove that the pieces work together: the model is fake.
- Turn keys and rate limits live in memory, so agent-service and gateway run as one replica each.

## Repository layout

```text
gateway/      entry point
services/     one folder per service, each with its own lockfile
libs/         shared code: auth, A2A, events, telemetry
deploy/       compose files, identity realm, database setup
scripts/      end-to-end checks
docs/         architecture and runbook
```

## Roadmap

Feedback on answers, human approval before email, an optional local model, conversation memory,
agent discovery through a registry.

## Author

Mario Avolio - [site](https://marioavolio.netlify.app/) -
[CV](https://marioavolio.netlify.app/Mario_Avolio_CV.pdf) - [GitHub](https://github.com/MarioAvolio)
