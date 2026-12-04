# Changelog

All notable changes to Virelo are recorded in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and Virelo will use [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
once releases start.

## [Unreleased]

First public version: milestone 1 (M1).

### Added

- Licence: AGPL-3.0-or-later, with SPDX identifiers in source files, and the
  project's community, licence and FOSS documentation.
- `install.sh` for Ubuntu and Debian: Docker CE, optional NVIDIA driver
  install (never replaces an existing driver), NVIDIA Container Toolkit with
  CDI, gVisor, data directories under `/srv/virelo`, generated secrets and
  master key, default model download (gpt-oss-20b on GPU, a Qwen3.5-4B GGUF
  on CPU), and the `virelo.service` systemd unit. GPU mode (vLLM) and CPU
  mode (llama.cpp).
- Operations scripts: `doctor.sh` (read-only health check, `--json`),
  `update.sh` (backup, pull, rebuild, migrate, restart), `backup.sh`
  (encrypted local restic backups, a daily timer that `install.sh` enables,
  and `--verify` to test-restore the latest snapshot), `restore.sh` and
  `uninstall.sh`.
- Least-privilege configuration: containers get only the settings they use;
  only the `migrate` job receives the database owner credentials.
- Docker Compose stack behind Traefik v3 on one hostname, path-routed:
  `/`, `/api`, `/admin`, `/ops/grafana`, `/ops/temporal`, `/ops/traefik`,
  `/docs/api`. Traefik reads Docker labels through a read-only socket proxy.
- Forward-auth gate: `/admin` and `/ops/*` require a signed-in superadmin
  with TOTP MFA.
- FastAPI backend (Python 3.12, SQLAlchemy 2 async, Alembic) with the
  `virelo-cli` command line (`db upgrade`, `admin ensure [--show-link]`, `email set`,
  `email test`, `models pull`, `models list`, `models bench`).
- Accounts: email + password (argon2id), email verification, sign-up modes
  `approval` (default), `open` and `invite`, password reset, account setup
  links, session management, TOTP MFA (mandatory for administrators), API
  key authentication in the backend.
- Workspaces with owner, admin, member and viewer roles, isolated by
  Postgres row-level security; the application connects as the
  `NOBYPASSRLS` role `virelo_app`.
- Chat agent built with Pydantic AI and run as a durable Temporal workflow;
  live events stream to the browser over Server-Sent Events and resume
  after a disconnect. Tools: current date/time, safe calculator, `fetch_url`
  with an SSRF guard that pins each connection to the checked public IP
  (blocks DNS rebinding and redirects to internal addresses).
- Per-user quotas set by administrators: concurrent runs, daily tokens,
  owned workspaces.
- Admin console: overview with service and GPU health, users (approve,
  reject, suspend, reactivate, grant or revoke admin, reset MFA, invite,
  quotas), runs, audit log, email provider and outbox, sign-up mode.
- Outgoing email through SMTP, Amazon SES SMTP, Resend or Brevo, with an
  outbox and a Temporal `SendEmail` workflow that retries.
- Application-level encryption of stored secrets (AES-256-GCM with
  per-purpose keys derived by HKDF from a master key kept outside the
  database).
- Monitoring: Prometheus, node-exporter, NVIDIA DCGM exporter, Loki, Grafana
  Alloy and Grafana with a provisioned "Virelo overview" dashboard. Alloy
  reads logs through the read-only Docker socket proxy. Usage reporting is
  off in every bundled component (including `--disable-reporting` for
  Alloy), and Grafana's Gravatar, external snapshots and news feed are
  disabled.
- Tests: unit tests for security helpers and agent tools, end-to-end M1
  flow (`infrastructure/tests/e2e.sh`), a durability test that kills the
  worker mid-run (`infrastructure/tests/durability.sh`), and a SQL test of
  row-level security isolation.
- GitHub Actions CI: lint, unit tests, migrations and RLS test, front-end
  builds, shellcheck, compose validation, SPDX header and forbidden-content
  checks, and a source SBOM.
- Release workflow (`.github/workflows/release.yml`): on a `v*.*.*` tag,
  images for backend, web, admin, browser, ComfyUI and speech pushed to
  `ghcr.io`, signed with cosign (keyless), CycloneDX SBOMs (syft) attached
  and attested, a source tarball with signed `SHA256SUMS`, and release notes
  from this file. `install.sh`/`update.sh --use-release <version>` verify
  the signatures and run those images (`compose.release.yaml`).
- `install.sh`/`update.sh`: a timed `docker pull` with a resumable HTTP/1.1
  download as fallback; optional, disk-checked download of the image, video
  and speech models on GPU hosts; the embeddings image chosen from the GPU's
  compute capability; the language model's GPU share computed for a single
  shared GPU; GPU settings recomputed on every run.

### Fixed

- `--cpu-only` is remembered, so `update.sh` no longer switches a CPU
  install on GPU hardware to GPU mode.
- `update.sh` downloads models a new version needs, and prints exact
  rollback commands (previous commit, snapshot id, image rebuild or release)
  whenever it fails after the code changed.
- `restore.sh` onto a fresh machine: database role passwords are re-keyed to
  the restored `virelo.env`, and the machine's hardware settings are kept;
  flags may come in any order.
- `uninstall.sh --purge-data` keeps the backup password with the backups.
- CDI: the installer's fallback spec path matches the toolkit's refresh
  service (or `/etc/cdi` on toolkits without it); `doctor.sh` checks both.
- Switching between CPU and GPU mode removes the other profile's containers.
- SeaweedFS and llama.cpp images pinned to versions.
- Model installs from the admin console no longer stay "queued" when the job
  cannot start or no worker serves the downloads queue; stale states are
  reset when the catalog syncs.
- Readiness (`/api/health/ready`) checks object storage.
- `VIRELO_MAX_UPLOAD_BYTES` is passed to the backend containers.

### Removed

- The SaaS design the project started from: billing (Razorpay, Stripe,
  Paddle), plans, subscription credits, Keycloak and a central account
  system. See [FOSS_CONVERSION_GAP_REPORT.md](FOSS_CONVERSION_GAP_REPORT.md).

[Unreleased]: https://github.com/AlzyWelzy/virelo/commits/main
