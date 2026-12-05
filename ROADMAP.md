# Roadmap

Milestones M1 to M7 are built. This file says what each milestone delivered
and what is still open; [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)
holds the test evidence for each feature, including what has **not** been
verified. Everything stays within the [FOSS policy](FOSS_POLICY.md): local
models first, no billing, no telemetry, no central account. Open an issue to
discuss priorities.

Hardware target used during development: 2× NVIDIA L4 (24 GB each), 16 vCPU,
60 GB RAM. GPU 0 runs the language model; GPU 1 runs embeddings, reranking,
speech and image/video generation. CPU-only installs stay supported with
reduced features (no media generation).

## M1: Foundation (done)

Installer for Ubuntu/Debian; accounts with email verification, approvals and
TOTP; workspaces isolated by Postgres row-level security; chat with a local
model on vLLM (or llama.cpp on CPU); durable agent runs on Temporal streamed
over SSE; admin console; outgoing email with an outbox; monitoring;
operations scripts (`doctor.sh`, `update.sh`, `backup.sh`, `restore.sh`,
`uninstall.sh`).

## M2: Models and knowledge (done)

Model registry and benchmarks; BGE-M3 embeddings and bge-reranker-v2-m3 on
GPU 1; knowledge bases with hybrid search, reranking and cited answers;
resumable chunked uploads into SeaweedFS; background jobs with queues per
resource and local quotas; research tools (self-hosted SearXNG, a sandboxed
headless browser).

## M3: Images and voice (done)

Done: image generation (FLUX.1-schnell, Qwen-Image), instruction editing
(FLUX.2 klein), upscaling (Real-ESRGAN), speech to text (Whisper
large-v3-turbo), text to speech (Kokoro and Qwen3-TTS, with voice design and
voice cloning only from consented voice profiles, decision D-27), the Studio
page, and media tools for the chat agent. Every output keeps its provenance
and lineage.

## M4: Agents (done)

Seven specialists (researcher, analyst, writer, knowledge, planner, coder,
reviewer) with hard limits on delegation depth, requests and tool calls;
custom agents and departments built from a tool registry with risk levels
and approvals; an evaluation lab; visual automations with triggers,
approvals and secrets.

## M5: Coding (done)

Code projects in per-project gVisor sandboxes (no network by default, no
capabilities, read-only root), a file and git API, a terminal, an optional
GitHub connection, the coding specialist, and the IDE page.

## M6: Video and connectors (done)

Video generation with Wan 2.2 TI2V-5B (text and image to video); a video
editor rendering with FFmpeg (timeline, transitions, audio ducking,
subtitles, platform presets, brand kits, templates); social publishing to
Mastodon, Bluesky, LinkedIn, X, Facebook Pages, Instagram, YouTube and
TikTok with scheduling, approvals and limits, all off until an administrator
configures them.

## M7: Community and integration (done)

Done: the Community Hub (signed packages, import with preview and conflict
handling, trust on first use, static HTTPS indexes anyone can host, no
central server); OIDC single sign-on and passkeys; webhooks, events, an MCP
server, SDKs and a CLI; comments, notifications and data export; self-healing
operations (health checks, incidents, guarded restarts, alerts, tracing);
signed release images with SBOMs; optional off-site backups; bring-your-own
keys for external AI providers, off unless an administrator enables them
(decision D-29).

## Next

Done since M7: the first tagged releases (0.1.0), CPU-only mode tested end
to end, continuous archiving of database changes with point-in-time recovery,
an egress proxy for user-chosen outbound connections, and Qwen3-ASR as an
optional transcription engine.

- Testing what has only been tested against stand-ins, which needs real
  accounts: social platforms other than Mastodon and Bluesky, external AI
  providers, and S3 or B2 off-site storage.
- Off-site copies of the point-in-time archive, so a lost server loses
  minutes rather than up to a day.
