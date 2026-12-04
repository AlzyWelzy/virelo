# Virelo

Virelo is a free, open-source, self-hosted "AI operating system": one
installer turns a Linux server, with or without NVIDIA GPUs, into a private
AI platform for you and the people you invite. Chat runs on a local model,
agent runs are durable, and every workspace is isolated in the database.

Virelo is at an early stage. Milestone 1 (M1) is built; most of the bigger
picture is planned work. See [Feature status](#feature-status) and
[ROADMAP.md](ROADMAP.md).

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
- **No paid AI APIs by default:** models run on your hardware. Bringing your
  own external API keys is planned (M7) and will be off by default.

Details: [FOSS_POLICY.md](FOSS_POLICY.md).

## Feature status

What exists today (M1):

| Area | Status |
| --- | --- |
| Installer for Ubuntu/Debian: Docker, NVIDIA driver (opt-in, never replaces one), NVIDIA Container Toolkit (CDI), gVisor, secrets, model download, systemd unit | Built |
| Accounts: email + password (argon2id), email verification, sign-up with admin approval (or open / invite-only), password reset, sessions | Built |
| TOTP two-factor authentication, mandatory for administrators | Built |
| Workspaces with roles (owner, admin, member, viewer), isolated by Postgres row-level security | Built |
| Chat with a local model, streamed live, with tools: date/time, safe calculator, URL fetch with SSRF guard | Built |
| CPU-only mode with llama.cpp (installer downloads a small model) | Built, not yet tested end to end |
| Durable agent runs on Temporal: a run survives a worker crash and completes once | Built |
| Admin console: users, approvals, quotas, sign-up mode, email provider and outbox, runs, audit log, service and GPU health | Built |
| Outgoing email via SMTP, Amazon SES SMTP, Resend or Brevo, with an outbox and retries | Built |
| Monitoring: Prometheus, Grafana dashboards, Loki logs, GPU metrics | Built |
| Operations scripts: `doctor.sh`, `update.sh`, `backup.sh` (restic, local, encrypted), `restore.sh`, `uninstall.sh` | Built |
| Personal API keys (`Authorization: Bearer vk_...`): create, list and revoke under **Settings → API keys** or `/api/auth/api-keys` | Built |
| GPU scheduler, model registry, embeddings, RAG over files, resumable uploads | Planned (M2) |
| Image generation, speech to text, text to speech | Planned (M3) |
| Multi-agent system, research agent, web browsing | Planned (M4) |
| Coding agent in gVisor sandboxes, built-in IDE | Planned (M5) |
| Video generation, social connectors | Planned (M6) |
| Community Hub, OIDC single sign-on, bring-your-own API keys | Planned (M7) |
| Signed release images (cosign keyless) with CycloneDX SBOMs attached to releases; `install.sh --use-release` verifies them ([docs/RELEASES.md](docs/RELEASES.md)) | Built, no release made yet |
| Off-site backups | Planned |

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
    api -.->|planned use, M2| s3[(SeaweedFS<br/>S3 storage)]
    api --> temporal[Temporal 1.32]
    worker[Worker<br/>Pydantic AI agents] --> temporal
    worker --> pg
    worker --> llm[vLLM on GPU<br/>or llama.cpp on CPU]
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
  runs the language model, GPU 1 is reserved for media and small models
  (later milestones).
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
- [docs/UPGRADE_GUIDE.md](docs/UPGRADE_GUIDE.md): what `update.sh` does, rollback, migrations
- [docs/BACKUP_AND_RESTORE.md](docs/BACKUP_AND_RESTORE.md) and
  [docs/DISASTER_RECOVERY.md](docs/DISASTER_RECOVERY.md): backups, off-site copies, rebuilding a lost host
- [docs/GPU_SETUP.md](docs/GPU_SETUP.md) and [docs/CPU_SETUP.md](docs/CPU_SETUP.md): drivers, CDI,
  GPU assignment and memory planning; CPU-only mode
- [docs/administration.md](docs/administration.md): users, approvals, quotas, email
- [docs/security.md](docs/security.md): security model
- [docs/cloudflare-tunnel.md](docs/cloudflare-tunnel.md): publishing with a Cloudflare Tunnel
- [docs/models.md](docs/models.md): models, GPU and CPU modes;
  [MODEL_REGISTRY.md](MODEL_REGISTRY.md): benchmarks behind the model choices
- [docs/development.md](docs/development.md): working on Virelo, running tests
- [docs/TECHNICAL_DECISIONS.md](docs/TECHNICAL_DECISIONS.md): architecture decisions and why
- [ROADMAP.md](ROADMAP.md), [CHANGELOG.md](CHANGELOG.md)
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
