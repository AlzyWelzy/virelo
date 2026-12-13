# Technical decisions

The architecture decisions behind Virelo, why they were made, and whether
they are built. Decisions keep the IDs they were given when the project was
planned (`F-` for the free-software direction, `D-` for the rest), so they
can be referred to in issues and pull requests.

Some IDs are not listed in full:

- **Omitted**: decisions about the maintainer's own server and working
  setup (access, credentials, accounts). They do not apply to other
  installations.
- **Withdrawn**: decisions from the project's earlier commercial design,
  removed when Virelo became free software. What replaced them is in
  [FOSS_CONVERSION_GAP_REPORT.md](../FOSS_CONVERSION_GAP_REPORT.md).

Status words: **Built** (in the code), **Verified** (tested on the
reference server, see [IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md)),
**Partly built**, **Planned** (see [ROADMAP.md](../ROADMAP.md)).

To propose a change to a decision, open an issue; larger changes follow the
process in [GOVERNANCE.md](../GOVERNANCE.md).

## Direction

Virelo is a free, open-source, self-hosted AI platform. It has no
subscriptions, payments, plans, credits, paid marketplace, required cloud
service, central account or telemetry. Each installation is independent.
This is binding: [FOSS_POLICY.md](../FOSS_POLICY.md).

## Free software

| ID | Decision | Why | Status |
| --- | --- | --- | --- |
| F-01 | Licence AGPL-3.0-or-later, with SPDX headers and registers of third-party, model and dependency licences, plus an SBOM | People who use a modified Virelo over a network can get its source; nobody can take it closed. Full comparison: [LICENSE_DECISION.md](../LICENSE_DECISION.md). | Built; CI checks the headers. Source SBOM in CI; the release workflow attaches a CycloneDX SBOM to every image (no release made yet). |
| F-02 | Public repository on GitHub, `AlzyWelzy/virelo` | Development in the open. | Built |
| F-03 | Login built into Virelo: email and password, MFA, passkeys, and optional OIDC single sign-on to a provider the administrator chooses | No external identity server is required to run Virelo, and no central account exists. | Built: email/password (argon2id), email verification, TOTP MFA (mandatory for administrators), passkeys, OIDC single sign-on, sessions, API keys. Verified through the API; real OIDC providers not tested. See [IDENTITY.md](IDENTITY.md). |
| F-04 | Sign-up needs an administrator's approval by default; per-user quotas | A shared server should not be open to anyone by default. Quotas keep it fair; they are limits, never prices. | Built. Approval flow verified. Sign-up modes `approval`, `open`, `invite`; quotas for runs, tokens, workspaces, jobs and storage (quotas not all covered by tests). |
| F-05 | Workspace isolation by API permission checks **and** Postgres row-level security, with tests across workspaces | A missing check in the API still cannot expose another workspace's rows. | Built and verified (`tests/sql/rls_isolation.sql`, end-to-end tests). See [security.md](security.md). |
| F-06 | `install.sh`, `doctor.sh`, `update.sh`, `backup.sh`, `restore.sh` and `uninstall.sh` from the start; the installer never silently replaces an existing NVIDIA driver | Anyone can reproduce an installation, and the maintainer's own server is set up the same way. | Built. Install, doctor, update and backup verified; a full restore and uninstall not yet. |
| F-07 | CPU-only mode with reduced features: llama.cpp for small language models, plus embeddings, speech to text and text to speech on CPU | Virelo should run on machines without a GPU. | Built: chat (llama.cpp) and embeddings/reranking on CPU; the video editor renders on the CPU. **Verified** on a fresh machine (`install.sh --cpu-only` on a new VM, 2026-12-13: chat with tools, knowledge, coding, backup and restore). Speech and image generation need a GPU, by design. See [CPU_SETUP.md](CPU_SETUP.md). |
| F-08 | Community Hub inside each installation: signed packages with permission manifests, a public index in a mirrorable git repository, imports untrusted until approved | Sharing agents, tools and workflows without a central server or account. | Built: signed `.vpkg` packages, import preview with per-tool confirmation of high-risk tools, imported automations disabled, trust on first use, static HTTPS indexes anyone can host. Verified; public indexes not tested. See [COMMUNITY_HUB.md](COMMUNITY_HUB.md). |
| (none) | No telemetry. Logs stay local, with configurable retention. | See [FOSS_POLICY.md](../FOSS_POLICY.md). | Built and verified (configuration). Loki and Prometheus keep 30 days. No optional diagnostics exist. |

## Access and network

| ID | Decision | Why | Status |
| --- | --- | --- | --- |
| D-01, D-02 | Omitted | Maintainer's own server access. | |
| D-03 | One public hostname, routed by path: `/` web app, `/api`, `/admin`, `/ops/grafana`, `/ops/temporal`, `/ops/traefik`, `/docs/api` | One certificate, one tunnel rule, same-origin cookies and API calls. | Built and verified |
| D-04 | Traefik on `127.0.0.1:8080`, with routes from Docker labels read through a read-only Docker socket proxy | Routes live next to the services they belong to; no container gets the Docker socket itself. | Built and verified |
| D-05 | The website is public. `/admin` and `/ops/*` are protected by Virelo's own superadmin login with MFA, through Traefik forward-auth. An access proxy in front (such as Cloudflare Access) is optional. | Security does not depend on a particular tunnel or proxy vendor. | Built and verified |
| D-06 | Containers listen on `127.0.0.1` only; Virelo does not change the firewall or SSH configuration | Nothing is exposed until the operator publishes it through a tunnel or proxy; the operator stays in charge of remote access. | Built: only Traefik publishes a port, on `127.0.0.1`. |
| D-07 | Resumable chunked uploads through the tunnel; long jobs run asynchronously with live progress | Tunnels and proxies limit request sizes (often 100 MB) and idle time. | Partly built: Virelo's own chunked upload API with 32 MB parts (not the tus protocol that was first planned), jobs with progress over Server-Sent Events. See [API_REFERENCE.md](API_REFERENCE.md). |

## Host

| ID | Decision | Why | Status |
| --- | --- | --- | --- |
| D-08 | NVIDIA driver: the newest `-server-open` package the OS offers, installed only on request (`--install-nvidia-driver`) and followed by one announced reboot. CUDA exists only inside containers. | A host has one driver; Virelo should not fight the operator over it. Keeping CUDA in images lets each service pin its own version. | Built. The reference server kept its existing driver. |
| D-09 | Docker CE and Compose from Docker's repository; NVIDIA Container Toolkit with CDI; gVisor | Compose is enough for one host and is familiar to operators. CDI is NVIDIA's current way to pass GPUs to containers. gVisor is for the planned code sandboxes. | Built and verified. Falls back to the distribution's `docker.io` when Docker has no release for the OS version. |
| D-10 | A systemd unit `virelo.service` runs Docker Compose with real readiness checks, restart policies, memory limits and log rotation | The stack must come back by itself after a reboot, in dependency order. | Built and verified (3 reboots, a chat run in flight survived). |
| D-11 | Data in `/srv/virelo/{config,secrets,models,data,objects,backups}`, outside the git checkout; new media jobs pause when the disk is 90 % full | Code and data are separate, so updates and backups are simple. | Built: data layout, and new jobs pause when the data disk reaches 90 % (resume below 85 %). |

## Core software

| ID | Decision | Why | Status |
| --- | --- | --- | --- |
| D-12 | Backend: Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2, uv | The AI ecosystem is Python; typed async web framework; locked dependencies. | Built |
| D-13 | Two Next.js and TypeScript apps with Tailwind: `web` for users and `admin` for administrators | The admin console can be gated separately at the proxy. | Built; interactive use against the live backend not fully verified. |
| D-14 | The newest stable PostgreSQL (19) with pgvector | One database for relational data, row-level security and vectors. | Built: `pgvector/pgvector:1.0.0-pg19-bookworm`. Temporal runs on it through its `postgres12` SQL plugin. |
| D-15 | Valkey | Redis-compatible and under a free licence. | Built (rate-limit counters). |
| D-16 | Temporal for all durable jobs, workflows and schedules | Chat runs, email delivery and jobs must survive crashes and reboots and complete exactly once. | Built and verified (worker killed mid-run; host rebooted mid-run). |
| D-17 | Pydantic AI agents with Temporal durable execution | Each model request and tool call becomes a Temporal activity with its own timeout and retries. | Built and verified. See [AGENT_GUIDE.md](AGENT_GUIDE.md). |
| D-18 | Withdrawn; replaced by F-03 | A bundled external identity server is no longer used; one can be connected through OIDC later. | |
| D-19 | Secrets in the database encrypted by the application with AES-GCM, keys derived from a master key outside the database, with key rotation; a dedicated secrets manager (OpenBao) later | A database dump alone must not reveal TOTP seeds or provider passwords. | Built and verified with per-purpose keys derived by HKDF (rather than per-workspace keys). OpenBao not built. |
| D-20 | SeaweedFS for S3-compatible object storage, behind a storage interface | Self-hosted, S3-compatible, replaceable. | Built (uploaded files). |
| D-21 | Prometheus, Grafana, Loki and the NVIDIA DCGM exporter; OpenTelemetry tracing; Langfuse later | Operators need metrics, logs and GPU figures on their own server. | Built: Prometheus, node-exporter, DCGM exporter, Loki, Grafana Alloy, Grafana and OpenTelemetry tracing into Tempo. Langfuse not built. |

## Models and GPUs

| ID | Decision | Why | Status |
| --- | --- | --- | --- |
| D-22 | GPU 0 runs the main language model full time; GPU 1 runs embeddings, speech and one image or video model at a time | Chat latency must not suffer from media jobs. | Built and verified: GPU 0 runs the language model; GPU 1 runs embeddings/reranking, speech and ComfyUI (one image or video job at a time). Single-GPU layout: [GPU_SETUP.md](GPU_SETUP.md#one-gpu). |
| D-23 | Benchmark candidate chat models on the real hardware; the winner runs full time | Choose by measured speed, context and tool calling, not by reputation. | Done for two models: `gpt-oss-20b` chosen, `Qwen3.8-27B-AWQ-INT4` rejected for one 24 GB GPU. See [MODEL_REGISTRY.md](../MODEL_REGISTRY.md). |
| D-24 | vLLM for language models, ComfyUI for images and video, a Python worker for other media | Widely used open-source servers for each kind of model. | Built: vLLM, ComfyUI, a speech service, and FFmpeg in the worker for the video editor. |
| D-25 | Images: Qwen-Image and FLUX.1-schnell, not FLUX.1-dev or Kontext-dev | Their licences allow commercial and non-commercial use; FLUX.1-dev's does not. | In the model catalog; no service runs them yet. |
| D-26 | Video: Wan 2.2 TI2V-5B with FFmpeg | Open licence, fits one GPU. | Built and verified: Wan 2.2 TI2V-5B text- and image-to-video; FFmpeg video editor. See [CREATIVE.md](CREATIVE.md). |
| D-27 | Speech: Kokoro and Qwen3-TTS for text to speech, Whisper large-v3-turbo for speech to text; voice cloning only with consent | Open licences, run locally. | Built and verified: Whisper large-v3-turbo, Kokoro, and Qwen3-TTS 1.7B (preset speakers, voice design, cloning only from a consented voice profile). See [VOICE.md](VOICE.md). |
| D-28 | Knowledge: BGE-M3 embeddings and bge-reranker-v2-m3 reranking | Multilingual, open licences, small enough to share a GPU. | Built (`embed` and `rerank` services, knowledge base API); not yet listed as verified. |
| D-29 | No paid AI services. Users may bring their own provider key, off by default. | Models run on your hardware. | No paid AI: built. Bring-your-own keys: built, off by default. See [EXTERNAL_PROVIDERS.md](EXTERNAL_PROVIDERS.md). |
| D-30 | A Hugging Face read-only token is optional and stored in `/srv/virelo/secrets` | Only gated models need one. | Built (`install.sh --hf-token-file`). |
| (none) | Models are never bundled or redistributed; each installation downloads them; restrictive licences are labelled | Model licences stay between the user and the model's authors. | Built. See [MODEL_LICENSES.md](../MODEL_LICENSES.md). |

## Agents, research and coding

| ID | Decision | Why | Status |
| --- | --- | --- | --- |
| D-31 | A core set of agents first (supervisor and specialists), with depth, budget and loop limits enforced in code from the start | Limits in prompts can be talked around; limits in code cannot. | Built: a supervisor with seven specialists, custom agents and departments; delegation depth, request, tool-call and output limits enforced in code. See [AGENT_GUIDE.md](AGENT_GUIDE.md). |
| D-32 | Web research through a self-hosted SearXNG, with citations per claim | No paid search API, no tracking. | Built and verified: self-hosted SearXNG; the research specialist returns findings with their source URLs. |
| D-33 | Code runs in gVisor sandbox containers managed by a sandbox manager | Untrusted code must not reach the host or other services. | Built and verified: `sandboxd` runs one gVisor container per code project through a filtering Docker API proxy. See [CODING.md](CODING.md). |
| D-34 | Built-in IDE: Monaco editor, terminal, file tree, git, test, log and preview panels | Built: Monaco editor, file tree, terminal, git and run panels. The page loads cleanly in a browser against the live stack; editing through it was not exercised. |
| D-35 | Browser automation with Playwright, inside sandboxes | Built: Playwright in a separate, isolated browser service (not inside the code sandboxes). |

## Email, backups and social

| ID | Decision | Why | Status |
| --- | --- | --- | --- |
| D-36 | Email through the administrator's own provider: SMTP, Resend, Brevo or Amazon SES; every message through an outbox | No vendor-operated email; messages are never lost while email is not configured. | Built. SMTP (Office 365) verified; Resend, Brevo and SES SMTP untested. |
| D-37, D-38 | Withdrawn | Payment and plan decisions from the commercial design. Local quotas set by administrators replace plans. | |
| D-39 | Omitted (the maintainer's initial administrator). For every installation: the first administrator comes from `install.sh --admin-email`, and administrators must use MFA. | | Built |
| D-40 | Local backups only for now: nightly encrypted restic snapshots plus a weekly restore test. A disk or machine loss loses them. | Simple and safe against mistakes; off-site storage is a choice each operator makes. | Built and verified: daily backups and `backup.sh --verify`; optional off-site copies (`backup.sh --offsite-setup`, tested against a local stand-in). The weekly automatic restore test is not built. See [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md). |
| D-41 | Withdrawn; replaced by F-02 | | |
| D-42 | Social media connectors, each waiting on the operator's own developer-app registration, with manual publishing packages until then | Each platform needs the operator's own credentials. | Built: connectors for eight platforms, each off until the administrator adds their own app credentials; publishing packages for manual posting. Verified against a fake Mastodon server only. See [SOCIAL_INTEGRATIONS.md](SOCIAL_INTEGRATIONS.md). |

## Scope and guardrails

| ID | Decision | Why | Status |
| --- | --- | --- | --- |
| D-43 | Milestone 1: the installer sets up host and stack; GPUs work in containers; the stack starts at boot; the site is public; sign-up with approval; streaming chat with a local model using real tools; jobs survive restarts and reboots; isolation tests pass; a status file marks everything VERIFIED or NOT VERIFIED | A small, complete, honest first milestone. | Done: [IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md) |
| (none) | After M1, in order: model platform and GPU scheduling; agents; coding and research; image, video and voice; social and automation; collaboration; Community Hub; install/update/backup polish; governance, CI and releases | | See [ROADMAP.md](../ROADMAP.md) |
| D-44 | Omitted | Change-control rules for the maintainer's own server. Virelo's scripts do not change SSH, firewall or DNS settings (D-06). | |
