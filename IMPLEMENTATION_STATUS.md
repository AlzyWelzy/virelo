# Implementation status

Milestone 1 (M1) and milestone 2 (M2) state as of 2026-12-04, measured on the reference server (2× NVIDIA L4 24 GB, 16 vCPU,
60 GB RAM, Ubuntu 26.04).

- **VERIFIED** means it was exercised on that server and the evidence is given.
- **NOT VERIFIED** means it is built but not yet proven, or not built at all.

Nothing on this page is assumed.

## M1 acceptance criteria

| # | Criterion | Status | Evidence |
|---|-----------|--------|----------|
| 1 | `install.sh` prepares the host and stack | **VERIFIED** | `sudo ./install.sh --public-url … --admin-email … -y` exits 0 on the reference server. Docker 29.10.1, existing driver 620.70.06 kept, NVIDIA Container Toolkit 1.20.2 with CDI, gVisor runsc, data dirs, secrets, model present, stack started, `virelo.service` enabled. |
| 2 | Both GPUs usable from containers | **VERIFIED** | `docker run --device nvidia.com/gpu=all … nvidia-smi -L` lists both L4s. GPU0 runs vLLM; GPU1 ran the Qwen benchmark container. |
| 3 | Stack starts at boot; jobs survive a reboot | **VERIFIED** | Host rebooted 3× on 2026-12-04: `virelo.service` brings every service up in dependency order (~90 s), `doctor.sh` 0 failures, all tests pass afterwards. `infrastructure/tests/reboot.sh`: a chat run in flight during a host reboot resumes and finishes `succeeded` with exactly one answer. (The first attempt failed because the worker gave up on the model server while vLLM was still loading. Model calls now retry with backoff for up to 20 min.) |
| 4 | Public URL live | **VERIFIED** | `https://<public host>/api/health/ready` → ready, `/login` 200, `/admin` → 302 to login, through Cloudflare Tunnel → Traefik. |
| 5 | Sign-up requires approval | **VERIFIED** | e2e `test_full_flow`: sign-up, email verify, `pending_approval` (login refused with a reason), admin approve, login. |
| 6 | Chat streams from the local LLM with real tools | **VERIFIED** | e2e: SSE delivers `thinking`/`text`/`tool_call`/`tool_result`/`done`; `calculate` gives the exact 1234.5 × 987.25 = 1218760.125; the follow-up turn keeps context (÷5 = 243752.025); usage recorded. |
| 7 | Jobs survive restarts | **VERIFIED** | `infrastructure/tests/durability.sh` runs `docker kill` on the worker mid-run. The run resumes, ends `succeeded`, and exactly one assistant message is saved. |
| 8 | Isolation | **VERIFIED** | Postgres RLS test `tests/sql/rls_isolation.sql` reports PASS. e2e checks that another user gets 404 for the conversation, workspace, run, run events, delete, members and post; a cross-site Origin is refused (403); `/admin` and `/ops/*` refuse non-admins and non-MFA sessions. |
| 9 | This file | **VERIFIED** | — |

## M2 (knowledge, files, jobs, research, specialists)

| Area | Status | Evidence |
|------|--------|----------|
| Schema 0003 (assets, uploads, jobs, usage, models, knowledge) with RLS | **VERIFIED** | Migration applied on the server; `tests/sql/rls_isolation.sql` extended to every new table (other user sees/changes nothing, cannot plant chunks; users cannot write usage events or the model registry) → PASS. |
| Job system (per-resource Temporal queues) | **VERIFIED (startup)** | Worker serves `virelo-main` + gpu1-media, gpu1-speech, gpu1-embed, cpu-media, cpu-default, downloads. End-to-end job runs: see the knowledge row. |
| Web search (SearXNG) and browser service | **VERIFIED** | e2e `test_research_agents.py`: the agent calls `web_search` and answers with a cited URL. The browser service passed 98 isolation tests (internal IPs, rebinding, redirects, subresources, WebSockets all refused). Both run on an internal `research` network plus egress-only internet; they have no route to backend services. |
| Supervisor delegation to specialists | **VERIFIED** | Same e2e: `delegate` → planner specialist, result returned, `usage.delegations == 1`. Unit tests cover limits (4 per turn, depth 1). |
| Durability after the specialist refactor | **VERIFIED** | `durability.sh` (worker killed mid-run) passes; M1 e2e passes. |
| Assets and chunked uploads | **VERIFIED** | e2e `test_m2_flow.py`: byte-identical download, sha256, Range (206), HTML/SVG served as attachments, a two-part upload (32 MB + 1 MB) with resume status, `parts_missing` 409, abort, delete; another user gets 404 everywhere. |
| Knowledge base: ingest, hybrid search, rerank | **VERIFIED** | Same test: Markdown and DOCX indexed through `knowledge.ingest` jobs (BGE-M3 on TEI, GPU1); the right document ranks first for two queries; reindex bumps the version; deleted documents disappear from results; the other user's searches see nothing. |
| Grounded chat | **VERIFIED** | The agent calls `search_knowledge` and answers with the port and year from the uploaded file. |
| API keys | **VERIFIED** | Shown once; act as the user (own workspace 200, other 404); cannot mint keys (403); revoked → 401. |
| Model registry, capacity, usage events | **VERIFIED** | `/api/admin/models` lists catalog entries with on-disk status; `/api/admin/capacity` reports queues and disk; `embedding_chars` and `llm_tokens` usage rows recorded. |
| Files and Knowledge web pages | PARTLY VERIFIED | Typecheck/build pass; flows exercised against a mock API in headless Chromium. Not yet against the live backend. |

## Components

| Area | Status | Notes |
|------|--------|-------|
| Traefik routing (`/`, `/api`, `/admin`, `/ops/*`, `/docs/api`) | VERIFIED | Status codes checked through `127.0.0.1:8080`. Admin/ops redirect to `<public>/login?next=…`. |
| Forward-auth (superadmin + TOTP) for `/admin`, `/ops/grafana`, `/ops/temporal`, `/ops/traefik` | VERIFIED | e2e plus curl. |
| Auth: argon2id passwords, email verification, TOTP, sessions, rate limits | VERIFIED | e2e (wrong TOTP code refused, MFA required before admin APIs). |
| Password reset, API keys, workspace member management | NOT VERIFIED | Built; no automated test yet. |
| Email (Office 365 SMTP) via outbox + Temporal | VERIFIED | `virelo-cli email test` delivered; the admin setup email reached `sent` on the first attempt. Resend, Brevo and SES SMTP code paths are untested. |
| Encryption at rest (AES-GCM, HKDF per purpose, key rotation) | VERIFIED | Unit tests: round-trip, purpose binding, tamper detection, rotation. |
| Agent tools (datetime, calculator, fetch_url) | VERIFIED | 63 unit tests (`infrastructure/tests/e2e.sh tests/unit`). fetch_url pins each connection to the IP it checked, so DNS rebinding and redirects to internal addresses are refused (tested), and real public HTTPS fetches work. |
| Web app (Next.js) | PARTLY VERIFIED | Builds, serves `/login` 200 behind Traefik, healthy. Browser flows were tested against a mock API. **Interactive use against the live backend is NOT VERIFIED.** |
| Admin console (Next.js) | PARTLY VERIFIED | Same as above. |
| Monitoring: Prometheus, node-exporter, DCGM, Loki, Alloy, Grafana | PARTLY VERIFIED | All running; Loki receives logs from all 18 services (through the read-only socket proxy). Dashboards not checked by eye. |
| No telemetry | VERIFIED (configuration) | Traefik `sendAnonymousUsage=false`, Grafana analytics/update checks/Gravatar/news/external snapshots off, Alloy `--disable-reporting`, Next.js telemetry off. CI rejects billing/analytics SDK references. |
| Least-privilege configuration | VERIFIED | api/worker environments contain no Postgres owner, Grafana or object-store secrets (`docker exec … env` checked); only the `migrate` job gets the owner URL. |
| `doctor.sh` | VERIFIED | Runs on the server: 0 failures, warnings only for the public URL (DNS) and, before the first backup, backups. |
| `backup.sh` (restic, local) + daily timer | VERIFIED | Snapshot created; `backup.sh --verify` restores the dumps into a throwaway Postgres with row counts equal to live; timer scheduled. |
| `restore.sh` on the live install | NOT VERIFIED | The dump/restore path is proven by `--verify`. A full in-place restore replaces live data, so it was not run. |
| `update.sh` | VERIFIED | `sudo ./update.sh` on the server (a git checkout of this repository): backup taken, `git pull --ff-only`, host config re-applied, images rebuilt, stack restarted, doctor 0 failures. |
| `uninstall.sh` | NOT VERIFIED | Destructive; shellcheck-clean only. |
| CPU mode (llama.cpp) | NOT VERIFIED | Compose profile and entrypoint exist; the default GGUF path is a placeholder and has not been run. |
| CI (GitHub Actions) | VERIFIED | All jobs green on GitHub: backend lint + unit tests, migrations + RLS on a fresh Postgres 19, web/admin typecheck + build, shellcheck + compose validation, SPDX/forbidden-content checks, source SBOM. |

## Language models

| Model | Status | Result |
|-------|--------|--------|
| openai/gpt-oss-20b (Apache-2.0) on one L4, vLLM 0.34, max_len 65536 | VERIFIED, **default** | 1 stream: TTFT 0.051 s, 59.9 tok/s. 8 concurrent: TTFT 0.112 s, 31.2 tok/s per stream, 246 tok/s aggregate. Tool calling works. |
| cyankiwi/Qwen3.8-27B-AWQ-INT4 on one L4 | VERIFIED, **rejected** | 14.5 tok/s single stream, 52 tok/s with 4 streams, KV cache ~15.8k tokens in total. Details in [MODEL_REGISTRY.md](MODEL_REGISTRY.md). |

## Known gaps and risks (to fix next)

1. **Egress for `fetch_url`.** The worker shares a network with internal services. Connections are pinned to checked public IPs, but a dedicated egress proxy or network would be defence in depth.
2. **Single-host backups.** Backups sit on the same disk. Copy `/srv/virelo/backups/restic` and `secrets/restic.password` elsewhere; offsite backups are not built.
3. **Client IP behind non-Cloudflare proxies.** Rate limits key on `CF-Connecting-IP`; another reverse proxy must strip that header (docs/cloudflare-tunnel.md).
4. **GPU1** now serves embeddings and reranking (TEI, ~1.4 GB each); image, video and voice come with the media services.
5. **Not built yet:** OIDC SSO, BYO external API keys, tus uploads, RAG, image/voice/video, multi-agent system, coding sandbox, Community Hub (see ROADMAP.md).
