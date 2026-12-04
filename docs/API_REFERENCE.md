# API reference

Every feature in the web app uses this API. The machine-readable schema is served by your installation at
`/api/openapi.json`, and interactive docs are at `/api/docs`. This page explains the conventions and lists
the endpoints by area.

## Conventions

- **Base URL:** `https://<your host>/api`.
- **Format:** JSON in and out, except uploads (multipart or raw bytes) and streams (Server-Sent Events).
- **Errors:** a non-2xx status with `{"detail": "message"}`, or `{"detail": {"code": "...", ...}}` when a
  client needs to branch on the reason (for example `mfa_required`, `email_unverified`, `parts_missing`).
- **IDs:** UUIDs, except model ids (`gpt-oss-20b`) and chunk ids (integers).
- **Times:** ISO 8601 with a time zone.
- **Isolation:** a workspace you are not a member of returns `404`, never `403`, so its existence is not
  revealed. Viewers get `403` on writes. The database enforces the same rules with row-level security.

## Authentication

| Method | How | Notes |
|--------|-----|-------|
| Session cookie | `POST /api/auth/login`, then the `virelo_session` cookie | For the web app. State-changing requests must be same-origin (checked from `Origin`). |
| API key | `Authorization: Bearer vk_…` | Create one under Settings → API keys or with `POST /api/auth/api-keys`. The key acts as you, with your workspaces and limits. It is shown once and only its hash is stored. A key cannot create other keys. |

Administrator endpoints (`/api/admin/*`) need a superadmin who has signed in with TOTP.

```bash
curl -H "Authorization: Bearer $VIRELO_KEY" https://virelo.example.org/api/auth/me
```

## Rate limits and quotas

Sign-in, sign-up and password endpoints are rate-limited per IP address. A user's job submissions are limited
by local quotas that an administrator can change per user (`PUT /api/admin/users/{id}/quotas`). The defaults
are 4 concurrent jobs, 200 images a day, 120 video seconds a day, 3600 speech seconds a day and 500 documents
a day. Going over a limit returns `429` with the reason. Quotas exist only to share one server fairly. There
is no billing.

## Auth and account

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/auth/signup` | Create an account (`approval` mode: an administrator approves it after the email is verified) |
| POST | `/auth/verify-email` | `{token}` from the email |
| POST | `/auth/login` | `{email, password}` → `{mfa_required}` |
| POST | `/auth/login/mfa` | `{code}` (TOTP) |
| POST | `/auth/logout` | |
| GET | `/auth/me` | Profile and workspaces with your role in each |
| POST | `/auth/password/forgot` · `/auth/password/reset` · `/auth/password/change` | |
| POST | `/auth/mfa/totp/setup` · `/enable` · `/disable` | |
| GET | `/auth/sessions` | Your signed-in sessions |
| POST | `/auth/sessions/revoke-others` | |
| GET / POST | `/auth/api-keys` | List keys, or create one: `{name}` → the key, shown once |
| DELETE | `/auth/api-keys/{id}` | Revoke a key |

## Workspaces

| Method | Path | Purpose |
|--------|------|---------|
| GET / POST | `/workspaces` | List, or create `{name}` |
| GET / PATCH / DELETE | `/workspaces/{ws}` | |
| GET / POST | `/workspaces/{ws}/members` | List, or invite `{email, role}` |
| PATCH / DELETE | `/workspaces/{ws}/members/{user}` | Change role or remove |

The roles are `owner`, `admin`, `member` and `viewer`.

## Chat

| Method | Path | Purpose |
|--------|------|---------|
| GET / POST | `/workspaces/{ws}/conversations` | |
| GET / PATCH / DELETE | `/conversations/{id}` | `GET` includes the messages |
| POST | `/conversations/{id}/messages` | `{content}` → `{message, run}`. Starts a durable agent run. Returns `409` while another run in the conversation is active. |
| GET | `/runs/{id}` | |
| POST | `/runs/{id}/cancel` | |
| GET | `/runs/{id}/events` | SSE: `thinking`, `text`, `tool_call`, `tool_result`, then `done` with the final run |

Runs are Temporal workflows. They survive worker crashes, restarts and host reboots.

## Files (assets)

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/workspaces/{ws}/assets` | Multipart `file` (and optional `name`), up to 64 MB |
| GET | `/workspaces/{ws}/assets` | List; filters in the OpenAPI schema |
| GET / PATCH / DELETE | `/assets/{id}` | `PATCH {name}` |
| GET | `/assets/{id}/content` | The bytes. Supports `Range`. Active types such as HTML and SVG are always sent as attachments. |

An asset records its `sha256`, its sniffed `mime` and `kind` (`image`, `video`, `audio`, `document` or
`file`), its `provenance` (for generated media: the model, the parameters and the job), and its `parent_id`
(lineage, for example an upscaled image's source).

### Large files: chunked upload

1. `POST /workspaces/{ws}/uploads {name, size_bytes, mime}` returns `{id, part_size, part_count}`.
   `part_size` is 32 MB, which stays under the 100 MB per-request limit of Cloudflare and most proxies.
2. `PUT /uploads/{id}/parts/{n}` with the raw bytes of part `n` (counted from 1). Every part is exactly
   `part_size` bytes except the last. Parts can be sent again and in any order.
3. `GET /uploads/{id}` returns `parts_received`. Use it to resume after a dropped connection.
4. `POST /uploads/{id}/complete` returns the asset. If parts are missing you get
   `409 {"detail": {"code": "parts_missing", "missing": [...]}}`.
5. `DELETE /uploads/{id}` aborts the upload and frees the storage.

The default maximum file size is 5 GB (`VIRELO_MAX_UPLOAD_BYTES`). Each user's storage is limited by the
`max_storage_gb` quota (default 50).

## Jobs

Every long-running operation is a job: document indexing, model installs, and image, video and speech
generation.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/jobs/kinds` | Available job kinds, with their queue and input JSON schema |
| POST | `/workspaces/{ws}/jobs` | `{kind, input, priority}`. Priority runs from 1 (highest) to 5. Levels 1 and 2 are for administrators only. |
| GET | `/workspaces/{ws}/jobs?kind=&status=` | |
| GET | `/jobs/{id}` | `{status, progress (0–1), output, error, …}`. While a job runs, `output.note` says what it is doing. |
| GET | `/jobs/{id}/events` | SSE: the job object whenever it changes, until it finishes |
| POST | `/jobs/{id}/cancel` | |
| GET | `/jobs/queues/info` | Resource queues and their concurrency |

The scheduler works through **resource queues**. Each queue is served by workers with a fixed concurrency,
so one heavy media job runs on the media GPU at a time while CPU work runs in parallel. If a worker dies,
its job retries automatically after a heartbeat timeout.

### Media job kinds

Image, video and speech generation run as jobs on the media GPU (GPU installs only). Each output is stored as
a new asset with `source: "generated"`, `provenance` (template, model files, parameters, seed, timings) and,
for edits, upscales, image-to-video and transcripts, `parent_id` pointing at the input file.

| Kind | Queue | Input (main fields) | Output |
|------|-------|---------------------|--------|
| `image.generate` | gpu1-media | `prompt`, `model` (`fast` = FLUX.1-schnell, `quality` = Qwen-Image), `width`, `height` (256–2048), `seed`, `count` (1–4), `negative` | `asset_ids`, `seeds` |
| `image.edit` | gpu1-media | `image_asset_id`, `prompt` (the instruction), `megapixels`, `seed` | `asset_ids` |
| `image.upscale` | gpu1-media | `image_asset_id`, `factor` (2 or 4) | `asset_ids` |
| `video.generate` | gpu1-media | `prompt`, `seconds` (0.5–5), `fps`, `orientation`, `steps`, `seed`; `image_asset_id` to animate an image | `asset_ids` (MP4) |
| `speech.tts` | gpu1-speech | `text` (≤5000 characters), `voice`, `speed`, `lang`, `name` | `asset_ids` (WAV), `duration_s` |
| `speech.transcribe` | gpu1-speech | `audio_asset_id`, `language`, `subtitles` | `.txt`, `.srt` and `.vtt` assets, `text`, `language` |

Input files must belong to the job's workspace. `GET /jobs/kinds` returns the full JSON schema of each input.

## Knowledge base

| Method | Path | Purpose |
|--------|------|---------|
| GET / POST | `/workspaces/{ws}/knowledge` | Collections |
| PATCH / DELETE | `/knowledge/{collection}` | |
| GET | `/knowledge/{collection}/documents` | |
| POST | `/knowledge/{collection}/documents` | `{asset_id}` or `{url, title?}` → document plus `job_id` (indexing starts) |
| GET / DELETE | `/knowledge/documents/{id}` | |
| GET | `/knowledge/documents/{id}/chunks?offset=&limit=` | The indexed passages |
| POST | `/knowledge/documents/{id}/reindex` | Re-parses and re-embeds the document. Its `version` goes up by one. |
| POST | `/workspaces/{ws}/knowledge/search` | `{query, collection_ids?, k?, rerank?}` → passages with `citation`, `score`, `source_url` |

Supported formats are PDF, DOCX, PPTX, XLSX, HTML, Markdown, CSV, JSON and plain text. Retrieval is hybrid:
semantic search (BGE-M3, pgvector HNSW) and keyword search (Postgres full text) are fused with reciprocal
rank fusion, then reranked by bge-reranker-v2-m3. The chat agent uses the same search through its
`search_knowledge` tool and cites passages as `[n]`.

## Agents and departments

Custom agents (instructions, tools, knowledge collections, limits, versions), departments, tool approvals and
the workforce dashboard. The full table is in [AGENT_GUIDE.md](AGENT_GUIDE.md#api); the main endpoints are
`GET/POST /workspaces/{ws}/agents`, `GET/PATCH/DELETE /agents/{id}`, `POST /agents/{id}/rollback`,
`GET/POST /workspaces/{ws}/departments` and `POST /approvals/{id}`.

## Webhooks and events

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/webhooks/event-types` | Event catalogue |
| GET / POST | `/workspaces/{ws}/webhooks` | List or create (owners and admins). The signing secret is shown once. |
| GET / PATCH / DELETE | `/webhooks/{id}` | |
| POST | `/webhooks/{id}/rotate-secret` · `/webhooks/{id}/ping` | |
| GET | `/webhooks/{id}/deliveries` · `/webhook-deliveries/{id}` | Delivery log |
| POST | `/webhook-deliveries/{id}/redeliver` | |
| GET | `/workspaces/{ws}/events?type=&after=` | The workspace event log (any member) |

Deliveries are signed with HMAC-SHA256 (`Virelo-Signature: t=…,v1=…`) and retried for about 23 hours. See
[WEBHOOKS.md](WEBHOOKS.md) for the payloads and how to verify them.

## MCP server

`POST /api/mcp` is a Model Context Protocol endpoint (Streamable HTTP) for AI clients. It accepts **API keys
only** and acts as the key's user. Tools: `list_workspaces`, `search_knowledge`, `list_assets`,
`get_asset_text`, `chat`, `list_job_kinds`, `submit_job`, `job_status`.

## SDKs and CLI

A Python SDK with a `virelo` command-line tool (`sdk/python`) and a dependency-free TypeScript SDK
(`sdk/typescript`) wrap this API; see [SDK.md](SDK.md).

## Administration

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/admin/overview` · `/admin/services` · `/admin/gpus` | Health and hardware |
| GET / POST | `/admin/users` | List with filters, or invite |
| POST | `/admin/users/{id}/{action}` | `approve`, `reject`, `suspend`, `reactivate`, `make-admin`, `revoke-admin`, `reset-mfa` |
| PUT | `/admin/users/{id}/quotas` | Local resource limits |
| GET / PUT | `/admin/settings/email` · `/admin/settings/signup` | |
| POST | `/admin/settings/email/test` | |
| GET | `/admin/outbox` · `/admin/runs` · `/admin/audit` | |
| POST | `/admin/outbox/{id}/resend` | |
| GET | `/admin/models?sync=` | The model registry: catalog, licence, size, VRAM, install status, benchmarks |
| POST | `/admin/models/{id}/install` | Download a model (a `models.install` job on the `downloads` queue) |
| GET | `/admin/capacity` | GPU memory and utilisation, disk, queue depth and installed models |

## Health

`GET /api/health/live` reports that the process is up. `GET /api/health/ready` reports whether the
database, Valkey, Temporal and object storage are reachable.
