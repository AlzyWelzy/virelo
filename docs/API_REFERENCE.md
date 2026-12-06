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
| POST | `/auth/login` | `{email, password}` → `{mfa_required}`. Failed attempts are limited per address and network (10 per 10 minutes) and per address (50) |
| POST | `/auth/login/mfa` | `{code}` (TOTP) |
| POST | `/auth/logout` | |
| GET | `/auth/me` | Profile and workspaces with your role in each |
| POST | `/auth/password/forgot` · `/auth/password/reset` · `/auth/password/change` | A reset ends every session and revokes every API key (`api_keys_revoked` in the answer) |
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

Each part is checked against its MD5 when it arrives, so completing an upload does not read the whole file
again: the asset's `sha256` is empty for a short time after `complete` and is filled in by a background
step. Uploads left unfinished for more than 24 hours are removed by the nightly maintenance.

The default maximum file size is 5 GB (`VIRELO_MAX_UPLOAD_BYTES`). Each user's storage is limited by the
`max_storage_gb` quota (default 50).

## Jobs

Every long-running operation is a job: document indexing, model installs, and image, video and speech
generation.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/jobs/kinds` | Available job kinds, with their queue and input JSON schema |
| POST | `/workspaces/{ws}/jobs` | `{kind, input, priority}`. Only kinds with `direct: true` in `/jobs/kinds` (media generation, speech, video render, branding); the others are started from their own endpoints (`403`). Priority runs from 1 (highest) to 5. Levels 1 and 2 are for administrators only. |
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
| `image.generate` | gpu1-media | `prompt`, `model` (`fast` = FLUX.1-schnell, `quality` = Qwen-Image), `width`, `height` (256–2048), `seed`, `count` (1–4), `negative`, `brand_kit_id`, `brand_logo` | `asset_ids`, `seeds` |
| `image.edit` | gpu1-media | `image_asset_id`, `prompt` (the instruction), `megapixels`, `seed` | `asset_ids` |
| `image.upscale` | gpu1-media | `image_asset_id`, `factor` (2 or 4) | `asset_ids` |
| `video.generate` | gpu1-media | `prompt`, `seconds` (0.5–5), `fps`, `orientation`, `steps`, `seed`; `image_asset_id` to animate an image | `asset_ids` (MP4) |
| `speech.tts` | gpu1-speech | `text`, `engine` (`kokoro` or `qwen3`), `voice`, `speed`, `lang`, `name`; Qwen3-TTS: one of `speaker` (+ `style`), `voice_description`, `voice_profile_id`, and `seed` ([VOICE.md](VOICE.md#generating-speech)) | `asset_ids` (WAV), `duration_s` |
| `voice.prepare` | gpu1-speech | started by `POST /workspaces/{ws}/voice-profiles`; checks the reference and consent recordings | the profile's `status` (`ready` or `rejected`) |
| `speech.transcribe` | gpu1-speech | `audio_asset_id`, `language`, `subtitles`, `engine` (`whisper` or `qwen3`; default: the server's, [models.md](models.md#speech-to-text-whisper-or-qwen3-asr)) | `.txt`, `.srt` and `.vtt` assets (provenance `model`: the engine that ran, and `fallback` if Qwen3-ASR was asked for but Whisper ran), `text`, `language` |
| `video.render` | cpu-media (every install) | a video project's timeline and presets; started by `POST /video-projects/{id}/render` | `asset_ids` (MP4, H.264/AAC) |
| `image.brand` | cpu-media (every install) | `image_asset_id`, `brand_kit_id`, `position` | `asset_ids` (PNG) |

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
| GET / POST | `/workspaces/{ws}/webhooks` | List or create (owners and admins). The signing secret is shown once. The URL must use `https://`, except for hosts on the local network; a stored public `http://` webhook is switched off on its next send, with the reason. |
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

## Comments and notifications

| Method | Path | Purpose |
|--------|------|---------|
| GET / POST | `/comments?target_type=&target_id=` | Threads on conversations, messages, files and knowledge documents; `@mentions` notify members |
| GET | `/comments/counts` | Comment counts per target |
| PATCH / DELETE | `/comments/{id}` | Your own comments (owners and admins can moderate) |
| GET | `/workspaces/{ws}/mentionable` | Members for @-autocomplete |
| GET | `/notifications` · `/notifications/unread-count` · `/notifications/stream` (SSE) | |
| POST | `/notifications/{id}/read` · `/notifications/read-all` | |
| GET / PUT | `/notifications/preferences` | In-app and email per notification type |

## Your data: export, import, deletion, retention

| Method | Path | Purpose |
|--------|------|---------|
| POST / GET | `/account/export` · `/account/exports` | Personal export (ZIP); the owner downloads it with a short-lived link |
| POST | `/exports/{id}/link` | A download link (`/exports/{id}/download?token=`, needs your session too) |
| POST / GET | `/workspaces/{ws}/export` · `/workspaces/{ws}/exports` | Portable workspace export |
| POST | `/workspaces/{ws}/import` | Import an export into this workspace (documents are re-indexed) |
| GET / POST | `/account/deletion` | Request deletion (re-authentication with a password and TOTP, a passkey, or an SSO sign-in in the last 5 minutes; `GET` lists the methods this session can use in `reauth`; 7-day grace period; signing in cancels it) |
| POST | `/auth/passkeys/reauth/options` | A single-use passkey challenge for re-authentication (account deletion) |
| GET / PUT | `/workspaces/{ws}/retention` | Delete conversations older than N days |
| GET | `/assets/{id}/lineage` | Ancestors and descendants of a file |

See [COLLABORATION.md](COLLABORATION.md) for shapes and limits.

## Automations

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/automation/node-types` · `/automation/templates` | Building blocks and starter templates |
| GET / POST | `/workspaces/{ws}/automations` | |
| GET / PUT / DELETE | `/automations/{id}` | A new version is kept on every change (`/automations/{id}/versions`) |
| POST | `/automations/{id}/runs` · `/automation-runs/{run}/cancel` · `/automation-runs/{run}/rerun` | |
| GET | `/automation-runs/{run}/events` | SSE: per-step status |
| POST | `/automation-approvals/{id}/decide` | Approve or reject a waiting step. High-risk steps (`high_risk: true`) are decided by workspace owners and admins only. |
| PUT / DELETE | `/workspaces/{ws}/automation-secrets/{NAME}` | Secrets usable only in HTTPS request steps to allowed hosts |
| POST | `/hooks/{token}` | Webhook trigger (the token is the credential). An `Idempotency-Key` header makes a repeated delivery within 24 hours return the first run (`duplicate: true`) instead of starting another. |

See [AUTOMATION.md](AUTOMATION.md).

## Code projects

Code projects live in a per-project gVisor sandbox: `/code/config`, `/workspaces/{ws}/code/projects`,
`/code/projects/{id}` (`/sandbox`, `/tree`, `/file`, `/mkdir`, `/move`, `/search`, `/run`, `/git/*`,
`/github/push`, `/github/pulls`, and the code index under `/index`: `map`, `symbol`, `references`,
`dependencies`, `affected`, `tests`, `duplicates`, `architecture`, `search` and `semantic`, see
[CODEBASE_INTELLIGENCE.md](CODEBASE_INTELLIGENCE.md#api)), the terminal WebSocket `/code/projects/{id}/terminal` (same-site Origin
required; viewers are refused), `/conversations/{cid}/project` to attach a project to a chat, and `/code/github`
for an optional personal GitHub token stored encrypted. Writes, runs and git changes need the editor role or
above. See [CODING.md](CODING.md#api) for the full table.

Coding sessions (an agent on its own branch and worktree) are under `/code/projects/{id}/sessions` and
`/code/sessions/{id}` (`/messages`, `/cancel`, `/pause`, `/resume`, `/changes`, `/checkpoints`, `/fork`,
`/archive`, `/unarchive`). Project variables are under `/code/projects/{id}/env`. Every project route takes
`?session=<id>` to work on a session's worktree. See [CODING_SESSIONS.md](CODING_SESSIONS.md#api).

Coding teams (several agents on one goal) are under `/code/projects/{id}/teams` and `/code/teams/{id}`
(`/tasks`, `/start`, `/cancel`, `/qa`, `/tasks/{key}/retry`, `/tasks/{key}/approve`). See
[CODING_TEAMS.md](CODING_TEAMS.md#api).

Background processes are under `/code/projects/{id}/processes` (`/{pid}/log`, `/{pid}/stop`), listening ports
at `/code/projects/{id}/ports`, and previews at `POST /code/projects/{id}/forward` (check and audit) and the
WebSocket `/code/projects/{id}/forward?port=` (one TCP connection to that port in the sandbox; an API key or a
same-site Origin). See [PREVIEWS.md](PREVIEWS.md#api).

## Video editor and brand kits

`GET /creative/presets` (platform presets); brand kits at `/workspaces/{ws}/brand-kits` and `/brand-kits/{id}`
(fonts: `POST /brand-kits/{id}/fonts` multipart `file`, `role`; `DELETE /brand-kits/{id}/fonts/{asset_id}`);
templates at `/workspaces/{ws}/video-templates` and `/video-templates/{id}` (built-in ids look like
`builtin:<key>`); projects at `/workspaces/{ws}/video-projects` and `/video-projects/{id}` (PATCH takes
`revision`; a stale one answers `409 revision_conflict`); `POST /video-projects/{id}/render` (`presets` up to
4, `quality`, `trim_to_max`) starts `video.render` jobs; `GET /video-projects/{id}/renders`. `image.generate`
accepts `brand_kit_id` and `brand_logo`; `image.brand` stamps a kit's logo on an existing image. See
[CREATIVE.md](CREATIVE.md).

## Social media

Platforms: `GET /social/platforms`. Per workspace under `/workspaces/{ws}/social/`: `accounts`,
`accounts/connect` (starts OAuth; the callback `GET /social/oauth/callback` is bound to the browser that started
it and single-use), `settings`, `pause`, `resume`, `posts`, `preview`, `assist`, `link-preview`, `media/prepare`,
`analytics`, `people`. Accounts at `/social/accounts/{id}`; posts at `/social/posts/{id}` with `/schedule`,
`/reschedule`, `/unschedule`, `/approve`, `/reject`, `/duplicate`, `/retry`, `/metrics`, `/package`. Media
served to platforms at `/social/media/{token}/{name}`. Administrators: `GET /admin/social/platforms`,
`PUT /admin/social/platforms/{key}` (app credentials, stored encrypted, never returned) and
`PUT /admin/social/network` (self-hosted servers on private addresses that may be contacted). Tokens are
never returned. See [SOCIAL_INTEGRATIONS.md](SOCIAL_INTEGRATIONS.md).

## Community Hub

Signed `.vpkg` packages of agents, automations, Studio and video templates, brand kits, prompt libraries and
knowledge collections. Format: `GET /hub/format`. Per workspace under `/workspaces/{ws}/hub/`: `installed`,
`browse` (cached indexes), `exportable`, `exports` (POST starts a signed export job), `imports` (POST uploads a
`.vpkg` and returns a preview; invalid packages answer `422 invalid_package` with `problems`),
`imports/from-index`, `library`. Previews at `/hub/imports/{id}`; `POST /hub/imports/{id}/apply` takes per-item
actions (create, rename, replace, skip) and per-tool confirmations for high-risk tools, and answers `409` when a
signer change or an unverified package has not been acknowledged. Imported automations always arrive disabled
without secret values. Administrators: `/admin/hub` (policy, publisher key, index sources, trusted and blocked
publishers). See [COMMUNITY_HUB.md](COMMUNITY_HUB.md#api) for the full table.

## Home, search and invitations

`GET /workspaces/{ws}/home` (dashboard: recent conversations and files, jobs, counts, knowledge stats);
`GET /me/usage` (the caller's usage against the effective local quotas); `GET /me/onboarding`;
`GET /workspaces/{ws}/search?q=&types=&limit=` (conversations, files, documents, collections, agents,
automations, projects; row-level security applies). Chat: `POST /conversations/{id}/messages` accepts
`attachments` (up to 10 asset ids of the same workspace), read by the agent's `read_attachment` tool;
`POST /conversations/{id}/retry` regenerates the last answer, or edits the last user message first when given
`content`. Invitations by email: `GET`, `POST /workspaces/{ws}/invitations`, `DELETE /invitations/{id}`
(owners and admins), `GET /me/invitations`, `POST /invitations/{id}/accept` and `/decline`. An invitee can
only accept or decline; it cannot change the role. See [USER_GUIDE.md](USER_GUIDE.md#api).

## Voice profiles

`GET /voice/engines` (Kokoro voices; Qwen3-TTS speakers, languages and the installed modes; `409` on CPU
installs, `503` while the speech service is down) and `GET /voice/consent` (the statements to affirm and the
phrase to speak). Per workspace: `GET`, `POST /workspaces/{ws}/voice-profiles` (multipart: `name`,
`speaker_name`, `consent_basis`, `consent_affirmed`, `consent_version`, a `reference` recording of 3 to 60
seconds, optionally `spoken_consent`; starts a `voice.prepare` job). Profiles at `/voice-profiles/{id}`
(`GET`, `PATCH` name, description and language, `DELETE` removes the recordings). A profile can be used for cloning only once its status is
`ready`. See [VOICE.md](VOICE.md#voice-profiles).

## External AI providers (off by default)

Nothing reaches an external provider until a super administrator switches the feature on with
`GET`, `PUT /admin/external-ai`; until then adding a provider answers `409 external_ai_disabled`. `GET /external-ai/status`,
`POST /external-ai/acknowledge` (the one-time acknowledgement each user gives before their messages go to an
external model). Per workspace: `GET`, `POST /workspaces/{ws}/ai-providers` (owners and admins; the key is
stored encrypted and never returned), `GET /workspaces/{ws}/ai-models`, `PUT /workspaces/{ws}/ai-settings`
(the workspace default model). Providers at `/ai-providers/{id}` (`PATCH`, `DELETE`, `POST /test`,
`POST /models`); models at `/ai-models/{id}` (`PATCH`, `DELETE`). A conversation's model:
`GET`, `PUT /conversations/{id}/model`. Sending to an external model before acknowledging answers
`409 external_ai_ack_required`; a model that can no longer be used answers `409 external_model_unavailable`.
See [EXTERNAL_PROVIDERS.md](EXTERNAL_PROVIDERS.md#for-api-users).

## Evaluation lab

Datasets of test cases, runs against the chat agent, specialists, custom agents, departments or knowledge
search, and comparisons between runs: `/workspaces/{ws}/evals/datasets`, `/evals/datasets/{id}` (`/cases`,
`/import`, `/export`), `/workspaces/{ws}/evals/runs`, `/evals/runs/{id}` (`/results`, `/cancel`,
`/compare?other=`). See [EVALUATION.md](EVALUATION.md).

## Administration

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/admin/overview` · `/admin/services` · `/admin/gpus` | Health and hardware |
| GET / POST | `/admin/users` | List with filters, or invite. `setup_link` is returned only while email can't be sent; otherwise it is emailed (`emailed: true`) |
| GET / PUT | `/admin/settings/retention` | `{history_days}`: automation runs, decided approvals and agent invocations older than this are deleted nightly (default 90, 0 keeps everything; the audit log is never touched) |
| POST | `/admin/users/{id}/{action}` | `approve`, `reject`, `suspend`, `reactivate`, `make-admin`, `revoke-admin`, `reset-mfa` |
| PUT | `/admin/users/{id}/quotas` | Local resource limits |
| GET / PUT | `/admin/settings/email` · `/admin/settings/signup` | |
| POST | `/admin/settings/email/test` | |
| GET | `/admin/outbox` · `/admin/runs` · `/admin/audit` | While an email provider is configured, outbox `body` is `null` (`body_hidden: true`), so reset and setup links are not shown |
| POST | `/admin/outbox/{id}/resend` | |
| GET | `/admin/models?sync=` | The model registry: catalog, licence, size, VRAM, install status, benchmarks |
| POST | `/admin/models/{id}/install` | Download a model (a `models.install` job on the `downloads` queue). `503` when no worker serves that queue; the model then keeps its previous status |
| GET | `/admin/capacity` · `/admin/capacity/services` | GPU memory and utilisation, disk, queue depth, installed models; health of the model services |
| PUT / POST | `/admin/models/{id}/default` · `/admin/models/{id}/benchmark` | Default model per task; measure a model (`models.benchmark` job) |
| GET | `/admin/jobs` · `/admin/usage` · `/admin/usage.csv` · `/admin/storage` | Every job; usage by user, workspace and model; storage |
| GET / PUT | `/admin/quotas/defaults` · GET `/admin/quotas/users` | Local limits |
| GET | `/admin/ops/summary` · `/admin/ops/status` · `/admin/ops/incidents` | Service health, incidents with timelines and recovery actions |
| POST | `/admin/ops/restart` · `/admin/ops/incidents/{id}/resolve` | Guarded restarts (allowlist, rate limits, circuit breaker; always audited) |
| GET / PUT | `/admin/ops/admission` · `/admin/ops/maintenance` · `/admin/ops/alert-webhook` | Pause job admission, maintenance windows, signed alert webhook |
| GET / POST | `/admin/account-deletions` · `/admin/account-deletions/{user}/purge` | |
| GET / POST / PATCH / DELETE | `/admin/identity-providers` | OIDC/OAuth sign-in providers (see IDENTITY.md) |

## Health

`GET /api/health/live` reports that the process is up. `GET /api/health/ready` reports whether the
database, Valkey, Temporal and object storage are reachable, as
`{"status": "ready", "checks": {"database", "cache", "temporal", "storage"}}`. A bucket that does not exist yet
counts as ok, so a fresh install is not blocked.
