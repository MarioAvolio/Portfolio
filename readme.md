# AI Portfolio -- Microservices Hub

![A coordinator node linked to specialist modules](docs/images/hero.jpg)

This repository is a **microservices hub**: a single API **gateway** fronts a set
of independent **FastAPI microservices**, each demonstrating a slice of practical
**Generative AI + Cloud** engineering. Every project lives behind one unified
entrypoint and is queried through the same route.

The architecture follows a classic **API-gateway / service-registry** pattern:
the gateway holds a registry, aggregates health, and routes queries over HTTP to
decoupled services -- each with its own environment, dependencies and container.

## Local platform prototype

A multi-service AI platform that runs on one machine with no API keys and no cloud calls: the
model is a deterministic fake and all data is invented. The demo login and passwords are in
`.env.example`.

```bash
docker compose --env-file .env.example up -d --build --wait      # full, graph in Neo4j
docker compose --env-file .env.lite.example up -d --build --wait # lite, graph in Postgres
uv run --directory scripts python smoke.py                       # end-to-end checks
```

Memory in use, one `docker stats` sample right after the checks:

| Profile | Containers | RAM | Largest |
|---|---|---|---|
| Lite | 13 | 1.34 GiB | Keycloak 0.62 GiB |
| Full | 14 | 2.34 GiB | Neo4j 0.91 GiB, Keycloak 0.62 GiB |

Demo page: http://127.0.0.1:8000/ui/chat.html (mail: http://127.0.0.1:8025, traces:
http://127.0.0.1:16686). After changing `.env.example` passwords, start with `down -v` first.

| Service | What it does |
|---|---|
| gateway | OIDC check, per-user rate limit, job ownership, fixed-path proxy, demo pages |
| platform-api | users, model prices, BU/team/user limits, usage ledger, audit, upload |
| agent-service | tool-using chat with a hard per-turn budget and idempotent requests |
| tool-server | MCP tools: team-scoped vector and graph search, email to teammates |
| worker | outbox events: ingestion and email, dedup, delayed retry, dead letter |

Tests run per project, as in CI: `uv run pytest -q` and `uv run ruff check .` inside `gateway`,
`libs/platform_common` and each folder under `services/`. Database, broker and graph tests need
`TEST_DB_DSN`, `TEST_AMQP_URL` and `TEST_NEO4J_URL`; without them they are skipped.

Substitutes: RabbitMQ for a cloud service bus, a volume for blob storage, Postgres and pgvector
for managed SQL and search, Keycloak for the identity provider. Cloud adapters are not built.

### Agent frameworks

| Service | Framework | Why there | Offline test |
|---|---|---|---|
| agent-service | LangGraph | explicit model/tool graph, the default engine | `test_agent_service.py` |
| agent-service | Microsoft Agent Framework | second engine over the same tools and budget | `test_agent_service.py` |
| portfolio-assistant | LangChain | retrieval chain over documents | `test_offline_chain.py` |
| deep-research | OpenAI Agents SDK | planner, search and writer agents | `test_offline_agents.py` |
| market-sentinel | CrewAI | role-based analyst crew | `test_offline_crew.py` |

AutoGen is not added: Microsoft Agent Framework is its successor and already covers that style.
The three original services need their `ai` extra for these tests (`uv run --extra ai pytest`).

## Architecture

```text
   browser / client
        |  log in (OIDC + PKCE)            +----------+
        +--------------------------------> | Keycloak |  tokens with roles as scopes
        |                                  +----------+
        v
   gateway :8000   token check, rate limit, job ownership, console and chat pages
        |
        +-- /gateway/api/v1/services/{name}/...
        |      +-- portfolio-assistant   RAG (LangChain + Chroma)
        |      +-- deep-research         research jobs (OpenAI Agents SDK)
        |      +-- market-sentinel       SWOT jobs (CrewAI + SQLite)
        |
        +-- /api/chat ------------------> agent-service   LangGraph or Agent Framework
        |                                    |-- reserve / commit --> platform-api
        |                                    +-- MCP tools ---------> tool-server
        |
        +-- /api/usage, /api/admin,
            /api/documents -------------> platform-api    limits, ledger, audit
                                             | outbox
                                             v
                                          RabbitMQ --> worker --> ingestion, Mailpit

   Postgres + pgvector: ledger, chats, search   Neo4j: graph (full)   Jaeger: traces
```

The platform services are not published: clients reach them only through the gateway, and each one
checks the Keycloak token again. Service-to-service calls use the agent's own token plus the end
user's token. The three original services are also reachable as follows.

One way in: `POST /gateway/api/v1/services/{name}/query`. The gateway forwards
the request body verbatim to the target service and relays the response. If a
service is down or unconfigured it returns `503` -- the hub degrades gracefully.
Async services (`deep-research`, `market-sentinel`) return a `job_id`, polled via
`GET /gateway/api/v1/services/{name}/jobs/{job_id}` until `status` is `done`.
Every routed call carries an `X-Request-ID` onward to downstream services for end-to-end correlation.
An optional `GATEWAY_API_KEY` guards `/query`, `/jobs` and `/audit` with a bearer token; unset, the hub stays open for the demo.

## Services

| Service | Path prefix | Status | What it does |
| --- | --- | --- | --- |
| [`gateway`](gateway/readme.md) | `/gateway/api/v1` | [free] | Registry, health aggregation, query routing |
| [`portfolio-assistant`](services/portfolio-assistant/readme.md) | `/portfolio-assistant/api/v1` | [free] probes, [key:query] | RAG chatbot over Mario Avolio's professional profile (LangChain + Chroma) |
| [`deep-research`](services/deep-research/README.md) | `/deep-research/api/v1` | [free] probes, [key:query] | Multi-agent web research producing a structured report (OpenAI Agents SDK) |
| [`market-sentinel`](services/market-sentinel/readme.md) | `/market-sentinel/api/v1` | [key:query] | SWOT competitive intelligence (CrewAI + SerperDev + SQLite) |

`[free]` runs at **~$0** (no API key). `[key:query]` = the functional `/query` route needs
an `OPENAI_API_KEY`; without it the service returns `503` and the hub still runs.
All services share the same `src/<package>` layout.

## Repository structure

```text
Portfolio/
├─ gateway/                  # API gateway: registry + routing (FastAPI, uv)
├─ services/
│  ├─ portfolio-assistant/   # RAG chatbot + FastAPI adapter (LangChain + Chroma)
│  ├─ deep-research/         # multi-agent research + FastAPI adapter (OpenAI Agents SDK)
│  └─ market-sentinel/       # competitive intelligence (CrewAI + SQLite)
├─ docker-compose.yml        # orchestrates all services
├─ .github/workflows/ci.yml  # lint + tests per service
└─ readme.md
```

Each service is self-contained: its own `pyproject.toml`, [**uv**](https://docs.astral.sh/uv/)
lockfile, tests and Dockerfile. The `gateway` service
follows the `src/<package>` layout (app factory, operational probes,
dependency injection, domain-error envelopes).

## Getting started

```bash
# 1) Run the full stack
docker compose --env-file .env.example up -d --build --wait
#    gateway: http://localhost:8000/gateway/api/v1/services
#    console: http://localhost:8000/ui/

# 2) Or run gateway standalone
cd gateway && uv sync && uv run pytest -q && uv run python -m gateway
```

Heavy services (\`portfolio-assistant\`, \`deep-research\`) run locally via \`uv run python -m
portfolio_assistant\` / \`uv run python -m deep_research\` with the relevant
API key -- see each service's readme.

## LLM Providers

portfolio-assistant supports multiple LLM providers. Set `llm_provider` in
`services/portfolio-assistant/src/portfolio_assistant/webserver/configs/files/local.yml`:

| Provider | `llm_provider` | Model | API key |
| --- | --- | --- | --- |
| OpenAI | `openai` | `gpt-4.1-nano` | `OPENAI_API_KEY` |
| Google | `google` | `gemini-2.0-flash` | `GOOGLE_API_KEY` (Google AI Studio) |
| HuggingFace | `hf` | `HuggingFaceH4/zephyr-7b-beta` | `HF_TOKEN` |
| Ollama | `ollama` | `llama3.2:1b` | none (local inference) |

Pull the Ollama model: `ollama pull llama3.2:1b`

Embeddings are configured separately via `rag.embeddings`.

## Documentation

Internal documentation lives in [`docs/`](docs/):

- [Architecture](docs/ARCHITECTURE.md) -- components, topology, request flow, health model
- [Conventions](docs/CONVENTIONS.md) -- the shared `src/<package>` service layout and rules
- [Runbook](docs/RUNBOOK.md) -- how to run, test and operate every service

**Flow diagrams:**

| | |
|---|---|
| [![Gateway routing](docs/diagrams/flow-gateway.svg)](docs/diagrams/flow-gateway.svg) | [![Async job pattern](docs/diagrams/flow-async-job.svg)](docs/diagrams/flow-async-job.svg) |
| Gateway routing flow | Async job pattern |
| [![RAG pipeline](docs/diagrams/flow-rag.svg)](docs/diagrams/flow-rag.svg) | |
| RAG pipeline (portfolio-assistant) | |

## Roadmap

Each step is a self-contained increment (a PR) adding one demonstrable
competency:

1. **Hub foundation** [done] -- gateway (registry + routing), uv workspace, Docker, CI.
2. **Existing projects onboarded** [done] -- `portfolio-assistant` and `deep-research`
   refactored into the `src/<package>` layout as full microservices behind the
   gateway.
3. **Real LLM providers** [done] -- OpenAI, Google, and HuggingFace providers for
   \`portfolio-assistant\`.
4. **Hub console** [done] -- a dependency-free static UI served by the gateway:
   live service registry, sync query, and async job polling through one entrypoint.
5. **Call audit trail** [done] -- the gateway records every routed call (service, kind,
   status, latency) in a bounded in-memory ring, exposed as `GET /audit` and shown by
   the console.
6. **Traceable relay** [done] -- the gateway forwards its request id to every downstream
   call and retries a connection-level blip, so one id joins hub, audit and service logs.
7. **Guarded entrypoint** [done] -- one shared API key, checked at the gateway before any
   routed call or audit read; unset by default, so the public demo stays open.
8. **Cloud storage** -- S3-compatible `StorageClient` (MinIO -> Cloudflare R2),
   persisting requests as a JSONL landing zone.
9. **Cloud deployment** -- gateway + services to Google Cloud Run (free tier);
   extend CI into CD.
10. **Agentic AI** -- a dedicated agent service with LLM tool-calling.
11. **Multi-cloud + lakehouse** -- Azure OpenAI / Azure Blob, Container Apps;
    batch job folding JSONL -> Parquet, queried with DuckDB; observability.

## Tech

Python, uv, FastAPI, Pydantic, httpx, pytest, Docker, GitHub Actions,
LangChain, ChromaDB, OpenAI Agents SDK, (planned) Gemini / OpenAI / Azure
OpenAI, MinIO / R2 / Azure Blob, Cloud Run / Azure Container Apps, DuckDB.

---

Mario Avolio - AI & Cloud Engineer
GitHub: https://github.com/MarioAvolio
LinkedIn: https://www.linkedin.com/in/mario-avolio-b6a52b1b8
