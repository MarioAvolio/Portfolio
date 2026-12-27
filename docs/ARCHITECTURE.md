# Architecture

Personal demo: a fake, deterministic model and invented data. No API keys, no cloud calls.

## Services

| Service | Role |
|---|---|
| gateway | OIDC check, per-user rate limit, fixed-path proxy, chat page |
| agent-service | coordinator (LangGraph), writer (Microsoft Agent Framework), model gate, idempotency |
| researcher | OpenAI Agents SDK agent; may only call the MCP tool `search_documents` |
| knowledge | LangChain retrieval over Markdown packaged with the service |
| reviewer | one CrewAI task: is the draft grounded in the evidence? |
| platform-api | users, model prices, BU/team/user limits, usage ledger, audit, upload |
| tool-server | MCP tools: team-scoped vector and graph search, email to teammates |
| worker | transactional outbox consumer: ingestion and email, retries, dead-letter queue |

Infrastructure: PostgreSQL with pgvector, Neo4j (full profile), RabbitMQ, Keycloak, Jaeger,
Mailpit.

## One turn

1. The gateway checks the token and forwards the message.
2. The input screen runs, then the idempotency key is claimed and a budget hold is reserved.
3. The coordinator routes: author question, email request or team question.
4. A team question goes to the researcher (evidence with ids), knowledge (answer guidelines),
   the writer (evidence only, no tools) and the reviewer. One rewrite at most.
5. The hold is settled with the tokens that were really used.

## Trust boundaries

- A specialist requires two tokens: a delegation token (a client without settlement scope) and
  the user's token. The coordinator's own service token is never forwarded.
- The specialists reach the model only through `/internal/llm/v1` of agent-service, with a random
  key that lives for one turn. Unknown or closed key, streaming or another model: refused.
- `send_email` additionally needs a secret only the coordinator holds.
- Evidence is built from real tool results. A cited id that is not in it means abstain.

## Trail and outcome

Each response lists the steps (`ok`, `failed`, `skipped`, duration) and, separately, how the turn
ended: `answered`, `degraded` (answered without guidelines) or `abstained`.

## Limits of this design

- Turn keys and rate limit are held in memory: one replica.
- The input screen is a few rules, not a safety product.
- The fake model checks plumbing, not the quality of any model.
