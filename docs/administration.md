# Administration

Administrators ("superadmins") manage one Virelo installation: who can sign
up, per-user quotas, outgoing email, and the operator tools under `/ops`.
There is no central Virelo account; everything here is local to your
server.

Administrators must have TOTP two-factor authentication enabled. Until they
do, the admin API refuses them and `/admin` and `/ops` redirect them to
**Settings → Security**. Administrators cannot switch MFA off for
themselves.

## The admin console

Open `/admin`. Sections:

| Section | What it does |
| --- | --- |
| Overview | Users by status, workspaces, conversations, runs and tokens in the last 24 hours, email problems, health of each service, live GPU figures |
| Users | Search and filter users; approve, reject, suspend, reactivate, make or revoke administrator, reset two-factor authentication; invite users; edit quotas |
| Runs | Recent chat runs: status, user, model, token usage, duration, Temporal workflow id |
| Jobs | Background jobs across every workspace (indexing, model installs, benchmarks, evaluations, image, video and speech), with filters, details and cancel |
| Models | The model catalogue (chat, embeddings, reranking, speech, images, video) with licence, size, VRAM, status, serving service and queue; install, benchmark, choose the default per task; observed performance |
| Capacity | Per-GPU memory, utilisation, temperature and power; model disk; queue depths incl. `gpu1-media` and `gpu1-speech`; inference service health; installed models by GPU |
| Usage | Use per user or per workspace over time, with charts and CSV export (for local quotas, not billing) |
| Quotas | Installation-wide quota defaults and every user's effective limits and current use |
| Audit log | Security-relevant events, filterable by action prefix (for example `auth.` or `admin.`) |
| Email | Provider settings, test message, outbox with resend |
| Sign-up | Registration mode |

Every change made here is written to the audit log.

## Creating administrators

The installer creates the first one from `--admin-email`. From the command
line, at any time:

```sh
./infrastructure/install/stack.sh exec api virelo-cli admin ensure --email admin@example.com --name "Ada Admin"
```

`admin ensure` creates the account as an active superadmin, or promotes and
activates an existing account. If the account has no password yet, it
issues a one-time setup link (valid 7 days) and queues it as an email.
When an email provider is configured, the link is only emailed; when none
is, or with `--show-link`, it is also printed. If the account already has
a password, it only promotes it.

In the console: **Users → (user) → Make administrator**, or **Invite user**
with the administrator option.

## Sign-up modes

Choose under **Sign-up**. The default comes from `VIRELO_SIGNUP_MODE` in
`/srv/virelo/config/virelo.env` (`approval` at install); the console
setting overrides it. Changing the mode does not affect existing accounts.

| Mode | What happens |
| --- | --- |
| `approval` (default) | Anyone can request an account. After they confirm their email address, the account waits as **Pending approval** and every active administrator gets an email. An administrator approves or rejects it under **Users**; approved users are emailed. |
| `open` | Anyone who confirms their email address gets an active account at once. `doctor.sh` warns about this mode. |
| `invite` | The public sign-up form is refused. Administrators use **Users → Invite user**; the invitee gets an active account and a one-time link (valid 7 days) to choose a password. The link is also shown to the administrator. |

Sign-up confirmation needs working email. Until email is configured, you
can still approve accounts that are waiting for email confirmation, or
invite people and hand them the setup link yourself.

## Managing users

| Action | Effect |
| --- | --- |
| Approve | Activates a pending, unverified or previously rejected account and emails the user |
| Reject | Marks the request rejected; the user cannot sign in |
| Suspend | Blocks sign-in and ends all of the user's sessions |
| Reactivate | Re-enables a suspended account |
| Make administrator / Revoke administrator | Grants or removes superadmin rights |
| Reset two-factor authentication | Removes the user's TOTP secret and ends their sessions; they enrol again at next sign-in |

You cannot suspend, reject, revoke admin rights from, or reset MFA for
your own account.

## Quotas

Quotas keep a shared server fair. They are limits, not prices: Virelo has
no billing and reports usage nowhere.

Each limit is resolved in three levels, the most specific winning:

1. the user's own value (**Users → Edit quotas**, or **Quotas → Edit**);
2. the installation default (**Quotas → Installation defaults**, stored in
   the `settings` table under `quotas.defaults`);
3. the built-in default below.

Leave a field empty to fall through to the next level. Changing a default
applies to the next request; nothing needs restarting. Both kinds of change
are written to the audit log (`admin.quota_defaults`, `admin.user_quotas`).

| Quota | Built-in default | Enforced |
| --- | --- | --- |
| Concurrent chat answers (`max_concurrent_runs`) | 3 | When a message is sent; extra requests get HTTP 429 |
| Daily tokens (`daily_tokens`) | No limit | Input + output tokens over the last 24 hours (chat answers, evaluation runs and benchmarks together), when a message is sent, when an evaluation starts and before each of its cases |
| Owned workspaces (`max_workspaces`) | 20 | When a workspace is created |
| Storage (`max_storage_gb`) | 50 GB | When a file is uploaded to Files |
| Concurrent jobs (`max_concurrent_jobs`) | 4 | When a background job is submitted (indexing, media, evaluations) |
| Documents per day (`documents_per_day`) | 500 | Knowledge-base documents indexed per rolling 24 hours |
| Images per day (`images_per_day`) | 200 | Generated images per rolling 24 hours |
| Video seconds per day (`video_seconds_per_day`) | 120 | Seconds of generated video per rolling 24 hours |
| Speech seconds per day (`speech_seconds_per_day`) | 3600 | Seconds of speech synthesised or transcribed per rolling 24 hours |

`PUT /api/admin/users/{id}/quotas` replaces the user's whole set of
overrides: send every value you want to keep.

Every chat turn is also limited to 16 model requests, 12 tool calls and
4,096 output tokens. These are code defaults (`backend/src/virelo/config.py`)
and are not configurable through `virelo.env`.

The **Quotas** page lists every user with their effective limit next to
current use (storage, active jobs, active answers, tokens in the last 24
hours, owned workspaces), so you can see who is at a limit.

## Models

**Models** groups the catalogue by task (chat, embeddings, reranking,
speech to text, text to speech, image generation, image editing, upscaling,
video). Each entry shows its licence, download size, the VRAM it needs, the
GPU it is assigned to, its status, and what runs it: the service (vLLM or
llama.cpp, TEI, ComfyUI, speech) and the job queue its jobs use
(`gpu1-media` for images and video, `gpu1-speech` for speech,
`cpu-default` for indexing). See [models.md](models.md) for the catalogue
itself and how serving works.

- **Install** downloads the weights as a `models.install` job. Progress is
  shown live on the page and under **Jobs**. For ComfyUI models, the
  install also links the downloaded files into ComfyUI's model folders.
  Installs, benchmarks and evaluations can only be started from their own
  pages and endpoints; the generic `POST /api/workspaces/{id}/jobs` refuses
  these kinds (403).
- **Make default** marks an installed model as the default for its task in
  the registry (`admin.model_default` in the audit log). It does not
  reconfigure what vLLM or TEI serve: change the served model as described
  in [models.md](models.md), then mark it here.
- **Benchmark** (installed chat, embedding and rerank models) runs a
  `models.benchmark` job on the `cpu-default` queue against the running
  inference server. It first checks that the server really serves that
  model, then measures:
  - chat: time to first token, decode tokens per second for one stream,
    and aggregate tokens per second with several concurrent streams;
  - embeddings: single-text latency and texts (and characters) per second
    for a batch;
  - reranking: single-query latency and query/passage pairs per second.

  The last five results are kept with the model and shown on the page. A
  benchmark is recorded in the administrator's first workspace and its
  tokens count toward that administrator's usage. Only one benchmark per
  model runs at a time.
- **Observed** (every model, and the only performance record for image,
  video and speech models, which have no synthetic benchmark): what the
  model did on this server in the last 30 days, from `usage_events` and the
  jobs table. For example images produced and GPU seconds per image, or
  seconds of speech and GPU seconds per second of audio, next to the
  median and 95th-percentile run time and the mean queue wait of the job
  kinds that use it. A media job that loads several files (a diffusion
  model, a text encoder, a LoRA) counts for every catalogue model among
  them.

On installations without a GPU (`gpu_count = 0`), image, video and speech
models are shown as unavailable: their services are not deployed and their
job kinds are refused.

## Capacity

**Capacity** refreshes every 5 seconds:

- per GPU: memory used of total, utilisation, temperature (highlighted at
  85 °C or more) and power draw, with the models assigned to it. These come
  from the DCGM exporter through Prometheus; when it is not reporting, the
  page says so and the rest still works;
- free and total space on the model disk, and the size of user files;
- each job queue with its jobs queued and running, its concurrency, how
  long the oldest queued job has waited, and the job kinds it runs. The
  GPU queues (`gpu1-media`: image and video generation, one at a time;
  `gpu1-speech`: text to speech and transcription) are marked unavailable
  on CPU-only installations;
- the inference services (chat model, embeddings, reranker, ComfyUI,
  speech) with their reachability and response time, the model the chat
  server reports, the GPU memory ComfyUI reports and whether the speech
  models are loaded. These probes refresh every 15 seconds and only call
  the installation's own internal services.

## Jobs

**Jobs** lists background jobs from every workspace, newest first, with
status, user, workspace, queue, time waited and time run. Filter by status,
kind (grouped by queue, with GPU-only kinds marked on CPU-only
installations), queue, or a user's email or workspace name. **Details**
shows the input, output, error and Temporal workflow id; for media jobs
also the produced files and timings. **Cancel** stops a queued or
running job at its next checkpoint and is audited as `admin.job_cancel`.

## Usage

**Usage** shows, per user or per workspace, for the last 7, 30, 90 or 365
days:

- one chart per kind of use recorded in `usage_events` (language-model
  tokens, embedded characters, images, video and speech seconds, ...);
- GPU seconds, storage added and jobs per day;
- a table per user or workspace; **Show only** narrows the charts to one;
- use by model (the model recorded with each usage event: the chat model,
  ComfyUI weight files, speech models), with events, quantity and GPU
  seconds.

Every chart has a **Show as table** view. **Export CSV** downloads the
daily figures per user or workspace (`day, user, user_id, kind, unit,
quantity, gpu_seconds, events`); the export is audited as
`admin.usage_export`. Cells that start with `=`, `+`, `-` or `@` are
prefixed with `'` so spreadsheets do not run them as formulas.

These figures exist for local quotas, fairness and capacity planning. They
are not billing records and never leave the server.

## Data retention

**Data retention** sets how long run history is kept, for the whole
installation: automation runs with their step records, automation approval
requests, agent tool-call approvals and agent invocation records
(`agent_invocations`, one row per API or MCP call of an agent). The
default is 90 days; 0 keeps everything. The nightly maintenance job
(`virelo-collab-daily`, 03:30 UTC) deletes rows older than that in batches
of 1,000. It never deletes the audit log, a run that is still going, or an
approval that is still waiting. Changes are audited as
`admin.settings_retention`.

The same job also aborts chunked uploads left unfinished for more than 24
hours and deletes their stored parts.

## Admin API

All under `/api/admin`, superadmin only (others get HTTP 403):

| Method and path | Purpose |
| --- | --- |
| `GET /jobs?status=&kind=&queue=&workspace_id=&user_id=&q=&limit=&offset=` | Jobs across workspaces, with counts per status and the known kinds and queues |
| `GET /jobs/{id}` | One job |
| `POST /jobs/{id}/cancel` | Cancel a queued or running job (409 when it has finished) |
| `GET /usage?days=&group=user\|workspace&id=` | Usage series, storage added, jobs per day and per-entity totals |
| `GET /usage.csv?days=&group=` | The same as CSV |
| `GET /storage` | Stored files: total bytes and count, by kind |
| `GET /quotas/defaults` | Built-in, installation and effective defaults |
| `PUT /quotas/defaults` | Replace the installation defaults (`null` or omitted = built-in) |
| `GET /quotas/users?q=` | Users with their overrides, effective limits and current use |
| `PUT /models/{id}/default` | Mark an installed model as the default for its task |
| `POST /models/{id}/benchmark` | Start a benchmark (`max_tokens`, `concurrency`, `repeats` optional) |
| `GET /capacity` | GPUs, disk, queues (queued, running, oldest wait, kinds, available) and installed models |
| `GET /capacity/services` | Reachability of the chat, embedding, reranking, ComfyUI and speech services |
| `GET /models/runtime?days=` | Per model: service, job kinds and queues, availability, observed usage and job timings |
| `GET /settings/retention` · `PUT /settings/retention` `{history_days}` | History retention in days (0 to 3650, 0 = keep forever) |

Every endpoint under `/api/admin` requires a superadmin with two-factor
authentication enrolled (TOTP or a passkey), also through API keys; a unit
test checks that no admin route is missing that guard. Every change made
through these endpoints is written to the audit log (`admin.*`). None of
them returns secrets: job inputs and outputs hold ids and parameters only.

## Email

Virelo sends email for account confirmation, approval notices, invitations,
password resets and administrator setup. Every message goes to an outbox
first, then a Temporal `SendEmail` workflow delivers it.

Supported providers:

| Provider | `--provider` | Needs |
| --- | --- | --- |
| Any SMTP server (including Office 365) | `smtp` | host, port, security (`starttls`, `ssl` or `none`), username, password |
| Amazon SES (SMTP interface) | `ses_smtp` | your SES SMTP endpoint, port 587 with `starttls`, SES SMTP username and password |
| Resend (HTTP API) | `resend` | API key; the from address must be on a domain verified with Resend |
| Brevo (HTTP API) | `brevo` | API key; the from address must be a sender verified with Brevo |

### In the admin console

**Email**: choose the provider, fill in the fields, save, then **Send
test**. Saved passwords and API keys are never shown again; leave the field
blank to keep the stored one.

### From the command line

`virelo-cli email set` reads the password or API key from standard input,
never from an argument, so it does not end up in your shell history or the
process list. Use `exec -T` so standard input reaches the container.

```sh
# SMTP
read -rs SMTP_PASSWORD
printf '%s\n' "$SMTP_PASSWORD" | ./infrastructure/install/stack.sh exec -T api \
  virelo-cli email set --provider smtp --from-address virelo@example.com --from-name Virelo \
  --host smtp.example.com --port 587 --security starttls --username virelo@example.com --secret-stdin
unset SMTP_PASSWORD

# Resend or Brevo: the API key goes on standard input
read -rs EMAIL_API_KEY
printf '%s\n' "$EMAIL_API_KEY" | ./infrastructure/install/stack.sh exec -T api \
  virelo-cli email set --provider resend --from-address virelo@example.com --secret-stdin
unset EMAIL_API_KEY

# Send a test message with the stored settings
./infrastructure/install/stack.sh exec api virelo-cli email test --to you@example.com
```

Without `--secret-stdin`, `email set` changes the other settings and keeps
the stored secret.

### Outbox

**Email → Outbox** lists every message with its status:

| Status | Meaning |
| --- | --- |
| `queued` | Waiting for delivery |
| `sent` | Accepted by the provider |
| `failed` | The last attempt failed (the error is shown). Delivery is retried up to 8 times with growing delays, up to an hour apart. |
| `not_configured` | No provider was set when delivery was attempted. Configure one, then **Resend**. |

Passwords and API keys for email are stored encrypted in the database (see
[security.md](security.md#encryption-of-stored-secrets)).

## Locked-out administrators

**Lost authenticator, another administrator exists:** they use **Users →
Reset two-factor authentication** on your account.

**Lost authenticator, no other administrator:** clear the TOTP secret
directly in the database, then sign in and enrol again:

```sh
./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -c \
  "UPDATE users SET totp_enabled = false, totp_secret_enc = NULL WHERE lower(email) = lower('admin@example.com');"
```

**Forgotten password:** use **Forgot password** on the sign-in page (needs
working email). Without email, clear the password and issue a new setup
link:

```sh
./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -c \
  "UPDATE users SET password_hash = NULL WHERE lower(email) = lower('admin@example.com');"
./infrastructure/install/stack.sh exec api virelo-cli admin ensure --email admin@example.com --show-link
```

These commands need shell access to the server, which is already full
control of the installation.

## Not available yet

- OIDC single sign-on (planned, M7).
- Bring-your-own external AI API keys (planned, M7, off by default).
