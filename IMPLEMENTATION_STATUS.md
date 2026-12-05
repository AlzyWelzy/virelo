# Implementation status

Milestone 1 (M1), milestone 2 (M2) and milestone 3 (M3) state as of 2026-12-04, measured on the reference server (2× NVIDIA L4 24 GB, 16 vCPU,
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
| Files and Knowledge web pages | **VERIFIED** (browser) | The browser check of every page (below) loaded both against the live stack without console errors or failed API calls; the Files page listed a file uploaded through the API (uploading through the page itself was not exercised). |

## M3 (media, agents, developer platform, identity, collaboration)

All e2e tests below ran on the reference server through Traefik (`infrastructure/tests/e2e.sh tests/e2e`):
12 passed, 1 skipped (the durability test, which `durability.sh` drives). Migrations `agents_01`,
`devplatform_01`, `auth_01` and `collab_01` applied to the live database after a `pg_dump`; every
`tests/sql/rls_*.sql` file (isolation, agents, devplatform, auth, collab) reports PASS on that database.

| Area | Status | Evidence |
|------|--------|----------|
| Image generation (FLUX.1-schnell; Qwen-Image), upscale (Real-ESRGAN) | **VERIFIED** | e2e `test_media.py`: a 768×512 PNG with the requested seed and model files recorded in provenance; a 2× upscale to 1536×1024 whose `parent_id` is the source. Benchmarks on GPU1 (L4): FLUX 7.8 s warm, Qwen-Image 27.9 s, upscale 8.8 s (`services/comfyui/README.md`). |
| Image editing (FLUX.2 klein), video (Wan 2.2 TI2V-5B) | **VERIFIED** | Benchmarks on the server (edit 7.8 s; a 2 s 1280×704 clip in about 163 s); the `image.edit` and `video.generate` job kinds pass e2e `test_media_heavy.py` (see the media row in the second integration round). |
| Speech: text to speech (Kokoro), transcription and subtitles (Whisper large-v3-turbo) | **VERIFIED** | Same test: a WAV voice-over, then transcribed back to text containing the sentence, with `.txt`, `.srt` and `.vtt` assets linked to the audio. |
| Voices: Qwen3-TTS preset speakers, voice design, consented voice profiles and cloning | **VERIFIED** (1.7B, GPU) | Migration `voice_01` applied on the live stack; `rls_voice.sql` PASS; e2e `test_voice.py` passed on GPU 1 in 40 s (voice design, profiles with typed and spoken consent checked by `voice.prepare`, a clone, refusals without consent or with a stale consent version, cross-workspace isolation, deletion, and Whisper round trips of the generated audio). The first run failed: PyTorch sent a matmul to a Triton kernel that needs a C compiler the image does not have; fixed with `TORCH_DISABLE_NATIVE_JIT=1`. GPU memory measured on an L4: about 5.2 to 5.3 GiB per process for a 22 s paragraph and 6.4 GiB at the 4,096-token limit, so the service now reserves 6.5 GB (the earlier estimate, 5.3 GB, was too low); real-time factor 0.71 to 0.74. Browser: 10/10 Playwright checks passed on the branch build (Studio voice-over with the three Qwen3-TTS sources, the new-profile dialog with consent and uploads, preview, viewers read-only, deletion, 390 px). NOT VERIFIED: the 0.6B models (not downloaded; their 4.5 GB need is an estimate). |
| Media isolation and limits | **VERIFIED** | Another user's job that names Alice's image fails with "does not exist in this workspace"; out-of-range input is refused with 422; GPU kinds are refused (409) in CPU mode (unit test). |
| Chat creates media | **VERIFIED** | The agent calls `create_image` and its answer links the real asset. The first run showed the model inventing an external URL; answers are now corrected after the turn and remote images are never loaded. |
| Studio web page | **VERIFIED** (loads in a browser) | The page loads in a browser against the live stack without console errors or failed API calls and works with the keyboard (browser check); generating media through the page by hand was not exercised (the same jobs are verified through the API). |
| Custom agents, departments, tool approvals, workforce | **VERIFIED** | e2e `test_agents.py`; `rls_agents.sql` PASS. |
| Webhooks, event log, MCP endpoint, SDKs | **VERIFIED** (API) | e2e `test_devplatform.py` (signed delivery, roles, isolation, MCP with API keys); SDK unit tests (49 Python, 35 TypeScript). Delivery to a real internet endpoint is not tested. |
| OIDC/OAuth sign-in, passkeys | **VERIFIED** (against test providers) | e2e `test_auth.py` and `test_auth_sso_flow.py` (6 tests: providers, account resolution, linking, a stolen callback URL, passkeys satisfying admin MFA). A security review found 13 issues; all are fixed and tested. Real Google/Microsoft/GitHub sign-in is not tested. |
| Comments, notifications, exports, import, account deletion, retention, lineage | **VERIFIED** | e2e `test_collab.py` (including three hostile archives refused) and `rls_collab.sql` PASS. Email delivery of notifications is only checked as far as the outbox. |

### Second integration round (automation, operations, admin console, coding, release, creative, social, hub, workspace experience)

After coding and release were merged too, the full e2e suite ran again on the server: **30 passed, 1 skipped**
(`test_durability`, which only runs when enabled because it restarts the worker).

Migrations `automation_01`, `ops_01` and `admin_01` applied to the live database after a `pg_dump`. The
full e2e suite then ran on the server: **16 passed** (M1, M2, media, research, agents, identity ×6,
collaboration, developer platform, automation, operations, admin). All eight `tests/sql/rls_*.sql` files
report PASS on the live database.

| Area | Status | Evidence |
|------|--------|----------|
| Visual automations (engine, editor, triggers, approvals, secrets) | **VERIFIED** (API) | e2e `test_automation.py`; `rls_automation.sql` PASS; 8 Temporal replay tests. A hang found while merging (a delay timer racing the run deadline) is fixed. Its pages load cleanly in a browser and work with the keyboard (browser check); building a workflow in the editor by hand was not exercised. |
| Operations: health checks, incidents, guarded restarts, alert webhook, tracing | **VERIFIED** (API) | e2e `test_ops.py` (it restarts `node-exporter` once through the recovery proxy); `rls_ops.sql` PASS. The recovery service starts with its allowlist; `cloudflared` and the data services are never restarted. Traces in Tempo are not checked by eye. |
| Admin console: models, capacity, jobs, usage, quotas; evaluation lab | **VERIFIED** (API) | e2e `test_admin.py`; `rls_evals.sql` PASS; a unit test checks that all `/api/admin` routes need a superadmin with MFA. Pages load cleanly in a browser and work with the keyboard (browser check). |
| Coding: code projects in a gVisor sandbox, files, git, terminal, GitHub, coder agent | **VERIFIED** (API) | Migration `coding_01` applied; e2e `test_coding.py` 11 passed (sandbox runs as uid 10001 with no capabilities, no network, no Docker socket and a read-only root; path traversal and symlink escapes refused; timeouts enforced; viewers read-only; cross-workspace isolation; the terminal's Origin check; the coder agent edits, tests and commits). `rls_coding.sql` PASS. Found and fixed while deploying: a symlink pointing outside a project could not be deleted through the file API. GitHub push and pull requests need a real token and are NOT VERIFIED; the IDE page loads cleanly in a browser (browser check); editing through it was not exercised. |
| Creative pipeline: video editor (timeline, trims, transitions, audio ducking, text, subtitles), 13 platform presets, brand kits, templates | **VERIFIED** (API) | Migration `creative_01` applied; e2e `test_creative.py` passed; `rls_creative.sql` PASS. FFmpeg 7.1 renders on the CPU in the worker with time, CPU, size and memory limits (a 1080x1920 render with crossfade, voice-over, ducked music, burned subtitles and watermark peaks at about 800 MB). Renders count against `renders_per_day`. `create_video_edit` is available to the chat agent and custom agents. NOT VERIFIED: `image.generate` with a brand kit on the GPU; the editor pages load cleanly in a browser, but editing a timeline by hand was not exercised. |
| Media: instruction image editing, text-to-video and image-to-video | **VERIFIED** | e2e `test_media_heavy.py` (FLUX.2 klein edit at 0.25 MP with lineage and cross-workspace refusal; Wan 2.2 TI2V-5B text-to-video and image-to-video, 9 frames at 960x960, MP4 output, parent lineage, 2.0 video-seconds metered): passed in 100 s on one L4. |
| Social media publishing: connected accounts, composer, scheduling, approvals, limits, analytics (Mastodon, Bluesky, LinkedIn, X, Facebook Page, Instagram, YouTube, TikTok) | **VERIFIED** (API, Mastodon protocol) | Migration `social_01` applied; `rls_social.sql` PASS; e2e `test_social.py` 2 passed on the live stack against a fake Mastodon server started by the test (OAuth with browser binding, encrypted tokens, isolation, publishing with media, retries, dry runs, scheduling, approvals, pause, limits, metrics). No real platform was contacted. The other seven adapters are tested only against mocked HTTP and are NOT VERIFIED against real platforms; every platform except Mastodon and Bluesky is off until an administrator adds its app credentials. Pages load cleanly in a browser and work with the keyboard (browser check). |
| Community Hub: signed `.vpkg` packages, export/import with preview and conflict handling, trust on first use, static HTTPS indexes, web and admin pages | **VERIFIED** (API and browser on a throwaway stack) | Migration `hub_01` applied on the live stack; e2e `test_hub.py` passed (export an agent from one workspace, import into another, verify the ed25519 signature); `rls_hub.sql` PASS. The agent's Playwright run on a throwaway copy of the stack passed 28/28 page checks (hostile packages refused, high-risk tools withheld unless confirmed, automations arrive disabled, viewers read-only, admin policy, indexes and publishers). Index fetching is unit-tested with mocked HTTP (private addresses and redirects refused); installing from a real public index is NOT VERIFIED. |
| Workspace experience: home dashboard, chat attachments, regenerate and edit, tool-call cards with sources, global search, invitations by email, onboarding, accessibility fixes | **VERIFIED** | Migrations `workspaceui_01` and `workspaceui_02` applied; e2e `test_workspaceui.py` passed on the live stack (the agent read an attached file with `read_attachment` and answered from it); `rls_workspaceui.sql` PASS. Found while deploying: `virelo-cli db upgrade` re-granted full UPDATE on every table, undoing the invitation's column grant so an invitee could change its role; fixed (only tables without any privilege are granted) and all 13 `rls_*.sql` pass on the live database. |
| Bring-your-own keys for external AI providers (off by default) | **VERIFIED** (API, stand-in provider) | Migration `byok_01` applied on the live stack; `rls_byok.sql` PASS; e2e `test_byok.py` passed. The "external" provider is an OpenAI-compatible provider pointed at the stack's own vLLM, so the whole path runs: off by default, the administrator's switch and allowed kinds, private addresses refused until allowed, the encrypted key never returned and rotated, the background key test, the one-time acknowledgement, a Temporal chat turn on the chosen model with usage recorded per model, cross-workspace isolation, viewers read-only, the workspace default, and clear refusals once switched off. The installation setting was restored to off afterwards. Browser: 15/15 Playwright checks passed on the branch build in a throwaway stack (providers page off and on, the admin switch, adding and testing a provider, the acknowledgement dialog, a chat answer with the "External" badge, viewers read-only, the agent builder and evaluation dialog, 390 px, no key in any API response). NOT VERIFIED: any real external provider (none was contacted, no real key used). After the merge, the chat page was checked again in a browser on the live stack (6/6: a file attached and read by the agent, edit restoring the text and the file, regenerate, no model menu while no external model exists, 390 px; no console errors, failed API calls or native dialogs). |
| **Browser check of every page** | **VERIFIED** (one page not reachable) | Playwright against the live stack and a branch build: every web and admin page loaded without console errors or failed API calls, was keyboard-navigable and fit 390 px and 1280 px; main actions exercised (chat, invitations, search, edit and regenerate). Not opened: an incident detail page (no incident existed). One bug found and fixed: invisible focus on zero-value bars of the admin usage chart. |
| Release engineering: signed release images, `--use-release`, installer and script hardening | **PARTLY VERIFIED** | Merged and deployed; the readiness check now includes storage (`ok` on the server). The release overlay validates for the gpu and cpu profiles and points every Virelo image (including recovery, sandboxd and the sandbox image) at ghcr. 128 shell-script checks pass on the server; shellcheck clean; 857 unit tests pass. The resumable image pull ran for real against Docker Hub and ghcr. NOT VERIFIED: the release workflow has not run yet (no release images exist), so `--use-release` signature verification and pull, and real runs of `install.sh`, `update.sh` rollback, `restore.sh` re-keying and the media model pulls, are untested. |

## Pre-launch hardening (December 2026)

An adversarial pass over everything built in M1 to M7, in three areas (identity; content; media and operations), each probed live with throwaway accounts and fixed with regression tests. Round 1 and identity round 2 are deployed; round 2 for content and for media and operations is in progress.

| Round | Status | Notes |
|-------|--------|-------|
| Identity, round 1 (sign-up, sign-in, MFA, passkeys, SSO, sessions, API keys, workspaces, members, invitations, admin, email) | **VERIFIED** | 36 live probes pass after deployment. Fixed: workspace-membership races (advisory lock), the last owner could be demoted or removed, files left behind when a workspace was deleted, a TOTP code usable twice inside its window, email header injection through names, and more (see `docs/IDENTITY.md`). |
| Identity, round 2 (decisions of the project owner) | **VERIFIED** | Migration `harden_identity_01` applied; `rls_workspace_owners.sql` PASS (16/16 RLS files). 13 live probes pass: the admin outbox hides message bodies and setup links once an email provider works; password reset also revokes API keys; failed sign-ins are limited per address and network (10) with a per-address ceiling (50 per 10 minutes), so an attacker elsewhere cannot lock the owner out; passkey-only and SSO-only accounts can delete themselves with a passkey or a fresh SSO sign-in; only owners manage owner rows, also in the database; turning off TOTP and removing the last passkey at the same moment can no longer leave an administrator without a second factor. |
| Content, round 1 (chat, files, knowledge, jobs, agents, automations, webhooks, external AI, evaluation) | **VERIFIED** | Live probes pass after deployment. Fixed: runs left active after a cancelled chat workflow, conversations longer than the model's context (history is now trimmed), invalid stored values returning 500 instead of 422, incoming-webhook tokens written to the access log, `knowledge.ingest` submittable directly, automation template limits and secret redaction, and more. |
| Media and operations, round 1 (speech, images, video editor, social, hub, coding sandbox, operations, admin scripts) | **VERIFIED** | 12 + speech live probes pass after deployment. Fixed: job heartbeats for long media jobs, double admission of jobs, script option parsing, `backup.sh` locking, `update.sh` handling of a failed backup, `uninstall.sh` purge guard, `doctor.sh --json` without `jq`, and more. Found by the live probe after deployment and fixed: a member editing an approved, scheduled social post got a 500 (the row was flushed before going back for approval). Found by the full e2e run and fixed: viewers got 404 instead of 403 on hub import apply/discard (the row was locked before the role check). |
| Full suite after the round-1 deployment | **VERIFIED** | Full e2e on the live stack: all passed except two tests that still used behaviour changed on purpose (`test_ops.py` submitted `knowledge.ingest` directly) or exposed the hub regression above; both fixed, redeployed and passing. RLS 16/16, script tests 32/32, unit tests 1334 passed, CI green. |

## Components

| Area | Status | Notes |
|------|--------|-------|
| Traefik routing (`/`, `/api`, `/admin`, `/ops/*`, `/docs/api`) | VERIFIED | Status codes checked through `127.0.0.1:8080`. Admin/ops redirect to `<public>/login?next=…`. |
| Forward-auth (superadmin + TOTP) for `/admin`, `/ops/grafana`, `/ops/temporal`, `/ops/traefik` | VERIFIED | e2e plus curl. |
| Auth: argon2id passwords, email verification, TOTP, sessions, rate limits | VERIFIED | e2e (wrong TOTP code refused, MFA required before admin APIs). |
| API keys, workspace member management | VERIFIED | e2e `test_m2_flow.py` (API keys: shown once, act as the user, cannot mint keys, revoked → 401); `test_m1_flow.py` and `test_workspaceui.py` (members, roles, invitations). |
| Password reset | **VERIFIED** (API) | e2e `test_harden_identity_data.py` and `test_harden_identity_round2.py`: the reset token (written to the database by the test, so no email is sent) sets a new password, confirms the address, ends every session and revokes every API key. Delivery of the reset email itself is covered only by the general email check above. |
| Email (Office 365 SMTP) via outbox + Temporal | VERIFIED | `virelo-cli email test` delivered; the admin setup email reached `sent` on the first attempt. Resend, Brevo and SES SMTP code paths are untested. |
| Encryption at rest (AES-GCM, HKDF per purpose, key rotation) | VERIFIED | Unit tests: round-trip, purpose binding, tamper detection, rotation. |
| Agent tools (datetime, calculator, fetch_url) | VERIFIED | 63 unit tests (`infrastructure/tests/e2e.sh tests/unit`). fetch_url pins each connection to the IP it checked, so DNS rebinding and redirects to internal addresses are refused (tested), and real public HTTPS fetches work. |
| Web app (Next.js) | VERIFIED (browser) | Every page loaded against the live stack in Playwright without console errors or failed API calls, at 1280 and 390 px, with the main actions exercised (see "Browser check of every page"). Some flows were only opened, not used by hand: noted in their rows. |
| Admin console (Next.js) | VERIFIED (browser) | Same check: every admin page loaded for a superadmin with MFA. |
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
2. **Off-site backups are opt-in.** Backups sit on the same disk until an administrator runs `sudo ./backup.sh --offsite-setup <repo>`; `doctor.sh` warns while there is no off-site copy. Off-site copy, `--verify --offsite` and the failure path were tested on the server against a local stand-in repository; real SFTP/S3/B2 backends and a full rebuild from an off-site copy are NOT VERIFIED.
3. **Client IP behind non-Cloudflare proxies.** Rate limits key on `CF-Connecting-IP`; another reverse proxy must strip that header (docs/cloudflare-tunnel.md).
4. **GPU1** serves embeddings and reranking (TEI, ~1.4 GB each), speech (2.8–3.8 GB) and ComfyUI (up to 15.5 GB, one job at a time). A heavy image or video job and transcription can run together; a second ComfyUI job waits in the `gpu1-media` queue.
5. **Voice cloning relies on consent the user affirms.** Virelo records typed consent, can require a spoken consent phrase, compares it with Whisper, and marks cloned audio as synthetic, but it cannot prove the speaker really agreed ([VOICE.md](docs/VOICE.md#consent-design)).
