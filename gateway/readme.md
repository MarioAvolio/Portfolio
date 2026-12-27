# Gateway

The gateway serves the Portfolio chat UI and forwards authenticated API
requests to the agent service and platform API.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/ui/`, `/ui/chat.html` | Chat UI |
| POST | `/api/chat` | Send a chat turn to the agent service |
| GET | `/api/usage/me` | Read caller usage |
| GET | `/api/admin/models` | List models |
| GET, PUT | `/api/admin/limits` | Read or update platform limits |
| POST | `/api/documents` | Submit a document |
| GET | `/ping` | Liveness probe |
| GET | `/gateway/api/v1/health` | Gateway health |
| GET | `/gateway/api/v1/ready` | Gateway startup readiness |
| GET | `/gateway/api/v1/status` | Gateway name, version and environment |

The probes are public and report the gateway's own state. The API returns
`503 service_unavailable` when its upstream cannot be reached.

## Configuration

Set `AUTH_MODE=oidc` and configure the OIDC issuer for API access. Send an
access token in the `Authorization: Bearer <token>` header. The gateway
requires `chat:use` for chat. The platform API enforces the scopes for its
routes. API access is closed when OIDC is disabled.

`RATE_LIMIT_PER_MINUTE` defaults to 60 per token subject across authenticated
routes. The gateway returns `429 rate_limited` with `Retry-After` when the
limit is reached.

`AGENT_SERVICE_URL` defaults to `http://localhost:5010`.
`PLATFORM_API_URL` defaults to `http://localhost:5011`. The gateway forwards
the caller's token and `X-Request-ID`. Chat also forwards `Idempotency-Key`
when supplied.

## Run

From the gateway directory:

```bash
uv sync
uv run python -m gateway
uv run pytest -q
```

Open `http://localhost:8000/ui/`. See the [root README](../readme.md) for
running the full stack.
