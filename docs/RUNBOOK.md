# Runbook

Needs Docker with Compose and [uv](https://docs.astral.sh/uv/). All passwords are fake demo
values in `.env.example`.

## Start and stop

```bash
docker compose --env-file .env.example up -d --build --wait      # full, graph in Neo4j
docker compose --env-file .env.lite.example up -d --build --wait # lite, graph in Postgres
docker compose --env-file .env.example down                      # add -v to drop the data
```

Demo users: `alice`, `bob`, `admin`, `carol` (no chat scope). After changing passwords in the env
file, start with `down -v` first.

## Addresses

| What | Address |
|---|---|
| Chat page | http://127.0.0.1:8000/ui/ |
| Mail sink | http://127.0.0.1:8025 |
| Traces | http://127.0.0.1:16686 |

## Checks

```bash
uv run --directory scripts python smoke.py                    # default checks
uv run --directory scripts python smoke.py --only reviewer_down
uv run --directory scripts python smoke.py --only alert
uv run --directory scripts python smoke.py --only down        # also: events, search
uv run --directory scripts python offline_proof.py            # clean clone, no egress
```

`offline_proof.py` uses its own compose project: stop the development stack first.

## Tests

Each project is tested in its own folder:

```bash
uv run pytest -q
uv run ruff check .
```

Projects: `gateway`, `libs/platform_common`, `services/{agent-service,researcher,knowledge,reviewer,platform-api,tool-server,worker}`.
Database tests need `TEST_DB_DSN` pointing at a disposable PostgreSQL with pgvector, else they are
skipped.

## Troubleshooting

- A 401 right after a login: the clock of the Docker VM drifts from the host. Restart Docker.
- The first turn after a start is slower: the frameworks load on first use.
