# Architecture

This describes what is built in milestone 1 (M1). Planned components are
marked as such.

## Overview

Virelo is a Docker Compose stack (`compose.yaml`, project name `virelo`)
on one Linux host. Every published port binds to `127.0.0.1`. Remote access
goes through a Cloudflare Tunnel or any reverse proxy that terminates TLS
and forwards to Traefik on `127.0.0.1:8080` (`VIRELO_HTTP_PORT`).

```text
             Browser
                │ HTTPS
   Cloudflare Tunnel / reverse proxy
                │ http://127.0.0.1:8080
           ┌────┴─────┐       forward-auth
           │ Traefik  │──────────────────────┐
           └────┬─────┘                      │
  ┌──────────┬──┴───────┬──────────┬─────────┴──┬─────────────┐
  /          /api       /admin     /ops/grafana  /ops/temporal  /ops/traefik
  web        api        admin      grafana       temporal-ui    (Traefik dashboard)
 (Next.js)  (FastAPI)  (Next.js)
               │
   ┌───────────┼─────────────┬────────────┬──────────────┐
 Postgres    Valkey       SeaweedFS     Temporal ◄──── worker ───► llm
 +pgvector   (cache,      (S3 object    (durable        (agents,    (vLLM on GPU or
 (RLS)       rate limits)  storage)      execution)      email)      llama.cpp on CPU)
```

## Routing

Traefik v3 discovers routes from Docker labels. It talks to Docker through
`tecnativa/docker-socket-proxy`, which exposes only read access to
containers and networks (`POST: 0`) on an internal network. Grafana Alloy
uses the same proxy to read container logs; neither mounts the Docker
socket itself. Only containers labelled
`virelo.stack=virelo` are routed.

| Path | Service | Access |
| --- | --- | --- |
| `/` | `web`: user-facing Next.js app | Public (login required inside) |
| `/api/*` | `api`: FastAPI backend | Public (per-endpoint auth) |
| `/docs/api` | `api`: redirects to `/api/docs` (OpenAPI UI) | Public |
| `/admin` | `admin`: Next.js admin console (`basePath: /admin`) | Superadmin + MFA (forward-auth) |
| `/ops/grafana` | Grafana | Superadmin + MFA (forward-auth) |
| `/ops/temporal` | Temporal UI | Superadmin + MFA (forward-auth) |
| `/ops/traefik` | Traefik dashboard | Superadmin + MFA (forward-auth) |

The forward-auth middleware `virelo-superadmin` calls
`/api/internal/forward-auth/superadmin` for every `/admin` and `/ops`
request. It passes only when the session belongs to an active superadmin who
has TOTP enabled and has completed MFA in that session. Browsers are
redirected to `/login` (or to Settings → Security to enrol MFA); other
clients get `401`. On success the API returns `X-Virelo-User-Email`, which
Grafana uses as an auth-proxy header to sign the administrator in.

## Networks

| Network | Purpose |
| --- | --- |
| `virelo_edge` | Traefik and the services it routes to |
| `virelo_backend` | Databases, Temporal, inference, monitoring, application |
| `virelo_socket` | Internal only: Traefik and Alloy ↔ socket proxy |

## Application

**API** (`virelo-api`, `backend/src/virelo/api`). FastAPI on Python 3.12,
SQLAlchemy 2 (async, psycopg 3), Pydantic. Routers: `system` (health,
forward-auth), `auth`, `workspaces`, `chat`, `admin`. Exposes Prometheus
metrics at `/api/metrics` to the internal network only.

**Worker** (`virelo-worker`). A Temporal worker on task queue `virelo-main`
in namespace `virelo`. It runs the workflows and activities below.

**Migrations** (`migrate` service). Runs `virelo-cli db upgrade` before the
API and worker start: Alembic migrations as the database owner, then grants
for the restricted `virelo_app` role. It is the only container that
receives the database owner credentials.

**Web and admin** (`apps/web`, `apps/admin`). Next.js 16 / React 19,
standalone output, Tailwind CSS. They call the API on the same origin.

### Chat run lifecycle

1. `POST /api/conversations/{id}/messages` checks the user's role and
   quotas, stores the message and a `runs` row, and starts the `ChatTurn`
   workflow (workflow id `chat-<run id>`).
2. The workflow loads the conversation history (activity), then runs the
   Pydantic AI agent. With Pydantic AI's Temporal integration, each model
   request and each tool call is a Temporal activity with its own timeout
   and retry policy.
3. Agent events (text, reasoning, tool calls and results) are published on
   the workflow's event stream (a Temporal Workflow Stream, through
   Pydantic AI's `AgentEventStream`). `GET /api/runs/{id}/events` relays them to
   the browser as Server-Sent Events. Each event has an id, so a browser can
   reconnect with `Last-Event-ID` and continue.
4. When the agent finishes, an activity saves the answer and token usage.
   If the worker dies mid-run, Temporal resumes the workflow on a restarted
   worker; the answer is saved exactly once
   (`infrastructure/tests/durability.sh` tests this).
5. Users can cancel a run; the workflow records it as cancelled.

Limits enforced in code: at most 16 model requests and 12 tool calls per
turn and 4,096 output tokens per response (defaults in
`backend/src/virelo/config.py`).

### Tools (M1)

| Tool | What it does |
| --- | --- |
| `current_datetime` | Current date and time in an IANA time zone |
| `calculate` | Arithmetic via a restricted AST evaluator (no `eval`); caps on expression length, exponent and factorial size |
| `fetch_url` | Fetches a public http(s) page and returns readable text, with an SSRF guard (see [security.md](security.md)) |

### Email

Messages are first written to `email_outbox` in the same transaction as the
action that caused them. After commit, the API starts a `SendEmail`
workflow, which delivers through the configured provider with up to 8
attempts and exponential backoff. Providers: SMTP (STARTTLS, TLS or plain),
Amazon SES SMTP, Resend (HTTP API), Brevo (HTTP API).
The admin console's outbox shows message bodies (which hold personal links)
only while no provider is configured; see [IDENTITY.md](IDENTITY.md).

## Data

**Postgres 19 + pgvector** (`pgvector/pgvector:1.0.0-pg19-bookworm`). Databases:
`virelo` (application), `temporal` and `temporal_visibility`. Extensions
`vector` and `pg_trgm` are installed in `virelo`.

Main tables: `users`, `sessions`, `api_keys`, `email_tokens`, `workspaces`,
`workspace_members`, `conversations`, `messages`, `runs`, `email_outbox`,
`system_settings`, `audit_log`.

**Row-level security.** The API and worker connect as `virelo_app`
(`NOSUPERUSER NOBYPASSRLS`). Every unit of work is one transaction that
first sets `virelo.user_id` and, for verified superadmin actions,
`virelo.is_admin`. Policies on `workspaces`, `workspace_members`,
`conversations`, `messages` and `runs` read these settings, so a missing
permission check in the API still cannot expose another workspace's rows.
See [security.md](security.md).

**Valkey** (`valkey/valkey:9.2-alpine`): rate-limit counters; append-only
persistence, 1 GB memory limit, no eviction.

**SeaweedFS**: S3-compatible object storage on `/srv/virelo/objects`,
internal only. In M1 it is provisioned and health-checked; file features
that use it are planned for M2.

**Temporal 1.32** with Postgres persistence, namespace `virelo` with 30-day
retention, and Temporal UI at `/ops/temporal`.

## Inference

| Mode | Service | Image | Default model | Served as |
| --- | --- | --- | --- | --- |
| GPU (profile `gpu`) | `llm` | `vllm/vllm-openai` | `openai/gpt-oss-20b`, 64k context, 90% of GPU memory | `virelo-chat` |
| CPU (profile `cpu`) | `llm-cpu` (network alias `llm`) | `ghcr.io/ggml-org/llama.cpp:server` | Qwen3.5-4B GGUF Q4_K_M, 8k context | `virelo-chat` |

Both expose an OpenAI-compatible API at `http://llm:8000/v1` on the
backend network only. The model is chosen in `/srv/virelo/config/llm.env`.
vLLM gets one GPU through CDI (`nvidia.com/gpu=${VIRELO_LLM_GPU:-0}`).
Model weights live in `/srv/virelo/models`. See [models.md](models.md).

Planned: a GPU scheduler and model registry (M2), media models on the second
GPU (M3).

## Monitoring

| Component | Role |
| --- | --- |
| Prometheus | Scrapes node-exporter, DCGM exporter, the API, vLLM, Temporal and Traefik; 30-day retention |
| node-exporter | Host CPU, memory, disk, network |
| DCGM exporter (GPU profile) | GPU utilisation, memory, temperature, power |
| Grafana Alloy | Lists containers and reads their logs through the read-only socket proxy, and ships them to Loki |
| Loki | Log storage, 30-day retention |
| Grafana | Dashboards at `/ops/grafana`; the "Virelo overview" dashboard is provisioned |

## Host integration

- `virelo.service` (systemd) runs `infrastructure/install/stack.sh up` at
  boot and `stack.sh down` at shutdown.
- Docker is configured with log rotation (20 MB × 5) and `live-restore`.
- gVisor (`runsc`) is installed and registered with Docker for the planned
  code sandboxes (M5); nothing uses it in M1.
- `virelo-backup.timer` (optional) runs `backup.sh` daily.

## Source layout

```text
install.sh, doctor.sh, update.sh, backup.sh, restore.sh, uninstall.sh
compose.yaml
backend/                  Python package `virelo` (API, worker, CLI, migrations)
apps/web/                 user-facing Next.js app
apps/admin/               admin console
infrastructure/install/   lib.sh (shared helpers), stack.sh (compose wrapper)
infrastructure/inference/ entrypoints for vLLM and llama.cpp
infrastructure/postgres/  first-start SQL (roles, databases, extensions)
infrastructure/temporal/  schema setup and dynamic config
infrastructure/monitoring/ Prometheus, Loki, Alloy and Grafana provisioning
infrastructure/tests/     durability test
tests/sql/                row-level security test
```
