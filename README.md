# Virelo

Virelo is a free, open-source, self-hosted "AI operating system": one
installer turns a Linux server, with or without NVIDIA GPUs, into a private
AI platform for you and the people you invite. Chat runs on a local model,
agent runs are durable, and every workspace is isolated in the database.

Milestones M1 to M7 are built: local chat and agents, knowledge bases,
image, video and speech generation, a video editor, a coding sandbox,
automations, social publishing, a Community Hub, single sign-on and
self-healing operations. Each feature is marked below as verified on a live
server or not. See [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) for
the evidence and [ROADMAP.md](ROADMAP.md) for what comes next.

## Free software, no strings

- **Licence:** GNU AGPL-3.0-or-later, for all Virelo code. See
  [LICENSE](LICENSE) and [LICENSE_DECISION.md](LICENSE_DECISION.md).
- **No billing of any kind:** no payments, subscriptions, credits or plans.
  Administrators set local usage quotas instead.
- **No telemetry:** Virelo never phones home. The usage reporting of bundled
  components (Traefik, Grafana, Grafana Alloy, Loki, vLLM, Next.js) is
  switched off in the configuration.
- **No central account:** each installation is fully self-hosted and has its
  own users.
- **No enterprise edition:** there is no paid or closed version.
- **No paid AI APIs by default:** models run on your hardware. Workspaces
  may use their own key for an external AI provider only after an
  administrator turns that on, and each user confirms once before their
  messages go to one ([EXTERNAL_PROVIDERS.md](docs/EXTERNAL_PROVIDERS.md)).

Details: [FOSS_POLICY.md](FOSS_POLICY.md).

## Feature status

"Verified" means the feature's end-to-end tests passed against a running
stack on the development server (2x NVIDIA L4). "API" means the backend was
tested end to end but the web pages were not yet checked in a browser.

| Area | Status |
| --- | --- |
| **Installer** for Ubuntu/Debian: Docker, NVIDIA driver (opt-in, never replaces one), NVIDIA Container Toolkit (CDI), gVisor, secrets, model downloads, systemd unit | Built; used for the development server |
| **Accounts and identity**: email + password (argon2id), verification, sign-up with approval (or open / invite-only), TOTP and passkeys, OIDC single sign-on, personal API keys, account deletion with a grace period | Verified (API); real OIDC providers not tested |
| **Workspaces** with roles (owner, admin, member, viewer), isolated by Postgres row-level security | Verified (row-level security tests for every feature run in CI) |
| **Chat** with a local model (`gpt-oss-20b` on vLLM), streamed live, tools: web search (self-hosted SearXNG), browsing, calculator, URL fetch with an SSRF guard | Verified |
| **Knowledge bases**: uploads (resumable), parsing, BGE-M3 embeddings, hybrid search with reranking, cited answers | Verified |
| **Agents**: 7 specialists with hard limits on delegation, custom agents and departments, tool registry with risk levels and approvals, evaluation lab | Verified (API) |
| **Media**: image generation (FLUX.1-schnell, Qwen-Image), instruction editing (FLUX.2 klein), upscaling, text- and image-to-video (Wan 2.2), speech to text (Whisper large-v3-turbo; Qwen3-ASR optional), text to speech (Kokoro; Qwen3-TTS optional) | Verified on 2x L4 |
| **Video editor**: timeline, trims, transitions, audio ducking, subtitles, 13 platform presets, brand kits, templates (FFmpeg on the CPU) | Verified (API) |
| **Coding**: projects in gVisor sandboxes with no network by default, files, git, terminal, optional GitHub, a coding agent; sessions that give each agent its own branch and worktree, with checkpoints, fork and archive | Verified (API; sessions also in a browser) |
| **Automations**: visual workflows with triggers, approvals and secrets, on Temporal | Verified (API) |
| **Social publishing**: Mastodon, Bluesky, LinkedIn, X, Facebook Page, Instagram, YouTube, TikTok; scheduling, approvals, limits | Verified against a fake Mastodon server; other platforms tested with mocked HTTP only |
| **Community Hub**: signed packages of agents, automations and templates, imported with a preview; static HTTPS indexes, no central server | Verified (API and browser on a test stack); real public indexes not tested |
| **Collaboration**: comments, notifications, shared conversations, data export and import | Verified (API) |
| **Developer platform**: webhooks, events, MCP server, SDKs and CLI | Verified (API); delivery to real external endpoints not tested |
| **Admin console**: users, approvals, quotas, models, capacity, jobs, usage, email, audit log, incidents | Verified (API) |
| **Operations**: health checks, incidents, guarded automatic restarts, alerting webhook, Prometheus, Grafana, Loki, Tempo tracing | Verified (API) |
| **Backups**: encrypted restic snapshots, test restores, optional off-site copies (SFTP, S3, B2, REST, rclone) | Verified with a local stand-in for off-site; real cloud backends not tested |
| **Releases**: signed images (cosign keyless) with SBOMs, `install.sh --use-release` | Built; no release made yet |
| CPU-only mode with llama.cpp | Built, not tested end to end |
| **Voices**: Qwen3-TTS preset speakers, voice design, and voice cloning only from consented voice profiles | Verified on an L4 (1.7B models) |
| **Bring-your-own keys** for external AI providers (OpenAI-compatible, OpenAI, Anthropic, Google, Mistral, OpenRouter), off by default | Verified (API) with the stack's own model server standing in for the provider; no real provider contacted |
| **Workspace experience**: home dashboard, chat attachments, regenerate and edit, global search (Ctrl/Cmd-K), invitations by email, onboarding | Verified; every page checked in a browser |

## Architecture

```mermaid
flowchart LR
  user([Browser]) -->|HTTPS| proxy[Cloudflare Tunnel<br/>or any reverse proxy]
  proxy -->|127.0.0.1:8080| traefik[Traefik v3]

  subgraph host[Your server: Docker Compose stack]
    traefik -->|/| web[Web app<br/>Next.js]
    traefik -->|/api, /docs/api| api[API<br/>FastAPI]
    traefik -->|/admin| admin[Admin console<br/>Next.js]
    traefik -->|/ops/grafana| grafana[Grafana]
    traefik -->|/ops/temporal| tui[Temporal UI]
    traefik -. forward-auth for /admin and /ops .-> api

    api --> pg[(Postgres 19 + pgvector<br/>row-level security)]
    api --> valkey[(Valkey)]
    api --> s3[(SeaweedFS<br/>S3 storage)]
    api --> temporal[Temporal 1.32]
    worker[Worker<br/>Pydantic AI agents] --> temporal
    worker --> pg
    worker --> llm[vLLM on GPU 0<br/>or llama.cpp on CPU]
    worker --> media[ComfyUI, speech,<br/>embeddings on GPU 1]
    worker --> sandboxd[sandboxd<br/>gVisor sandboxes]
    worker --> research[SearXNG and a<br/>headless browser]
    worker --> s3
    temporal --> pg

    prom[Prometheus] --> grafana
    loki[Loki] --> grafana
    alloy[Alloy] --> loki
  end
```

Everything listens on 127.0.0.1 only. Traefik routes one public hostname by
path. A chat message starts a Temporal workflow; the worker calls the model
and tools as Temporal activities, and the API streams events to the browser
over Server-Sent Events. More: [docs/architecture.md](docs/architecture.md).

## Requirements

- Linux x86_64. Ubuntu is the tested distribution; Debian is supported by the
  installer. Automatic NVIDIA driver installation is Ubuntu only.
- 16 GB RAM or more and 60 GB free disk under `/srv/virelo`.
- **GPU mode (default when an NVIDIA GPU is found):** a GPU with 24 GB of
  memory runs the default model, `openai/gpt-oss-20b`, with a 64k context.
  Development uses 2× NVIDIA L4 (24 GB each), 16 vCPU and 60 GB RAM: GPU 0
  runs the language model; GPU 1 runs embeddings, reranking, speech and
  image/video generation. Media features need the second GPU.
- **CPU mode (`--cpu-only`, or automatic without an NVIDIA GPU):** a small
  GGUF model (Qwen3.5-4B, Q4_K_M) on llama.cpp, downloaded by the
  installer. Much slower than a GPU, and not yet tested end to end. See
  [docs/models.md](docs/models.md).
- A domain name and a way to publish the server, such as a Cloudflare Tunnel
  ([docs/cloudflare-tunnel.md](docs/cloudflare-tunnel.md)) or any reverse
  proxy with TLS. For a quick local test, `http://localhost:8080` works.

## Quick install

```sh
git clone https://github.com/AlzyWelzy/virelo.git
cd virelo
sudo ./install.sh --public-url https://virelo.example.com --admin-email you@example.com
```

The installer is safe to re-run. It downloads the default model (about
14 GB in GPU mode; a small GGUF file in CPU mode), builds the images, starts the stack, enables
`virelo.service` so Virelo starts at boot, enables a daily local backup
(about 03:30), and creates the first administrator. All flags:
[docs/installation.md](docs/installation.md).

If the machine has a GPU but no driver, add `--install-nvidia-driver`,
reboot when asked, then run the same command again.

## First login and MFA

1. At the end of the install, the installer prints a one-time link (valid for
   7 days) to set the administrator's password. (No email provider is
   configured yet, so the link is printed; it also waits in the email
   outbox.) If it expires before the password is set, get a new one with
   `./infrastructure/install/stack.sh exec api virelo-cli admin ensure --email you@example.com --show-link`
2. Open the link, choose a password (10 characters or more) and sign in.
3. Go to **Settings → Security** and enable two-factor authentication with
   any TOTP app. Administrators must do this before `/admin` and `/ops` open.
4. Open `/admin` to set up email, choose the sign-up mode and approve users.
   See [docs/administration.md](docs/administration.md).

## Day-to-day operations

```sh
./doctor.sh                       # read-only health check of host, GPU, services and endpoints
sudo ./update.sh                  # backup, git pull, rebuild, migrate, restart, health check
sudo ./backup.sh                  # encrypted local backup with restic
sudo ./backup.sh --verify         # test-restore the latest snapshot into a throwaway database
sudo ./backup.sh --offsite-setup <repo>  # also copy every snapshot off this machine
sudo ./restore.sh latest          # restore the latest snapshot (replaces current data)
sudo ./uninstall.sh               # remove containers and services, keep data
./infrastructure/install/stack.sh ps            # docker compose with Virelo's settings
./infrastructure/install/stack.sh logs -f api
```

Grafana dashboards are at `/ops/grafana`, Temporal's UI at `/ops/temporal`
and Traefik's dashboard at `/ops/traefik` (administrators with MFA only).
API reference: `/docs/api`. More: [docs/operations.md](docs/operations.md).

## Documentation

- [docs/architecture.md](docs/architecture.md): components, request flow, data model
- [docs/installation.md](docs/installation.md): installer flags, data layout
- [docs/operations.md](docs/operations.md): services, updates, backups, logs, monitoring
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md): symptoms, causes and fixes
- [docs/MANUAL_TESTING.md](docs/MANUAL_TESTING.md): every feature, where to find it and how to check it by hand
- [docs/UPGRADE_GUIDE.md](docs/UPGRADE_GUIDE.md): what `update.sh` does, rollback, migrations
- [docs/BACKUP_AND_RESTORE.md](docs/BACKUP_AND_RESTORE.md) and
  [docs/DISASTER_RECOVERY.md](docs/DISASTER_RECOVERY.md): backups, off-site copies, rebuilding a lost host
- [docs/GPU_SETUP.md](docs/GPU_SETUP.md) and [docs/CPU_SETUP.md](docs/CPU_SETUP.md): drivers, CDI,
  GPU assignment and memory planning; CPU-only mode
- [docs/administration.md](docs/administration.md): users, approvals, quotas, email
- Features: [AGENT_GUIDE.md](docs/AGENT_GUIDE.md), [CREATIVE.md](docs/CREATIVE.md),
  [CODING.md](docs/CODING.md), [CODING_SESSIONS.md](docs/CODING_SESSIONS.md), [CODING_TEAMS.md](docs/CODING_TEAMS.md),
  [PREVIEWS.md](docs/PREVIEWS.md),
  [AUTOMATION.md](docs/AUTOMATION.md),
  [SOCIAL_INTEGRATIONS.md](docs/SOCIAL_INTEGRATIONS.md), [COMMUNITY_HUB.md](docs/COMMUNITY_HUB.md),
  [COLLABORATION.md](docs/COLLABORATION.md), [IDENTITY.md](docs/IDENTITY.md),
  [EVALUATION.md](docs/EVALUATION.md), [OPERATIONS_AUTOMATION.md](docs/OPERATIONS_AUTOMATION.md)
- Developers: [API_REFERENCE.md](docs/API_REFERENCE.md), [SDK.md](docs/SDK.md),
  [WEBHOOKS.md](docs/WEBHOOKS.md), [RELEASES.md](docs/RELEASES.md)
- [docs/security.md](docs/security.md): security model
- [docs/cloudflare-tunnel.md](docs/cloudflare-tunnel.md): publishing with a Cloudflare Tunnel
- [docs/models.md](docs/models.md): models, GPU and CPU modes;
  [MODEL_REGISTRY.md](MODEL_REGISTRY.md): benchmarks behind the model choices
- [docs/development.md](docs/development.md): working on Virelo, running tests
- [docs/TECHNICAL_DECISIONS.md](docs/TECHNICAL_DECISIONS.md): architecture decisions and why
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md), [ROADMAP.md](ROADMAP.md), [CHANGELOG.md](CHANGELOG.md)
- [SUPPORT.md](SUPPORT.md): where to ask for help, what to put in a bug report
- [CONTRIBUTING.md](CONTRIBUTING.md), [GOVERNANCE.md](GOVERNANCE.md),
  [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), [SECURITY.md](SECURITY.md)

## Licence

Copyright (C) 2026 The Virelo contributors.

Virelo is free software: you can redistribute it and/or modify it under the
terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version. If you run a modified Virelo for other people over a network,
you must offer them its source code.

Third-party components keep their own licences:
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md),
[DEPENDENCY_LICENSES.md](DEPENDENCY_LICENSES.md),
[MODEL_LICENSES.md](MODEL_LICENSES.md).
