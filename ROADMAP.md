# Roadmap

Milestones are delivered in order. Only M1 is built. Everything after it is
a plan and may change; open an issue to discuss. Each milestone stays within
the [FOSS policy](FOSS_POLICY.md): local models first, no billing, no
telemetry.

Hardware target used during development: 2× NVIDIA L4 (24 GB each), 16 vCPU,
60 GB RAM. GPU 0 runs the language model; GPU 1 is reserved for media and
small models from M2/M3 onwards. CPU-only installs stay supported with
reduced features.

## M1: Foundation (done)

- Installer for Ubuntu/Debian (`install.sh`): Docker, NVIDIA driver
  (opt-in, never replaces one), NVIDIA Container Toolkit with CDI, gVisor,
  data directories, secrets, model download, `virelo.service`.
- Built-in accounts: email + password (argon2id), email verification,
  sign-up with admin approval (or open / invite-only), TOTP MFA (mandatory
  for administrators), sessions; API key authentication in the backend.
- Workspaces with roles, isolated by Postgres row-level security.
- Chat with a local model (vLLM with `openai/gpt-oss-20b`, or llama.cpp in
  CPU mode), tools for date/time, calculation and URL fetching with an SSRF
  guard.
- Durable agent runs on Temporal, streamed to the browser over SSE.
- Admin console: users, approvals, quotas, sign-up mode, email, runs, audit
  log, service and GPU health.
- Email via SMTP, Amazon SES SMTP, Resend or Brevo, with an outbox.
- Monitoring: Prometheus, node-exporter, DCGM exporter, Loki, Alloy,
  Grafana.
- Operations scripts: `doctor.sh`, `update.sh`, `backup.sh`, `restore.sh`,
  `uninstall.sh`.

## M2: Models and knowledge (planned)

- GPU scheduler that shares GPUs between chat, embeddings and media jobs.
- Model registry with benchmarks (building on `virelo-cli models bench`).
- Embeddings with BGE-M3 and reranking with bge-reranker-v2-m3.
- Retrieval-augmented generation over uploaded files, using pgvector.
- Resumable uploads through Virelo's own chunked upload API (`POST /api/workspaces/{ws}/uploads`, then 32 MB parts that can be retried and resumed), stored in SeaweedFS.

## M3: Images and voice (planned)

- Image generation through ComfyUI with Qwen-Image and FLUX.1-schnell.
- Speech to text with Whisper large-v3-turbo.
- Text to speech with Kokoro and Qwen3-TTS.

## M4: Agents (planned)

- Multi-agent system: a core set of 7 agents, with hard limits on delegation
  depth, budget and loops, enforced in code.
- Research agent with a self-hosted SearXNG search engine.
- Web browsing with Playwright.

## M5: Coding (planned)

- Coding agent that runs code in gVisor sandboxes (gVisor is already
  installed by `install.sh`).
- Built-in IDE based on Monaco.

## M6: Video and connectors (planned)

- Video generation with Wan 2.2 TI2V-5B.
- Social media connectors.

## M7: Community and integration (planned)

- Community Hub, built into Virelo and backed by a git index of
  community-contributed agents, tools and workflows. No central server
  account is needed to use it.
- Optional OIDC single sign-on alongside built-in accounts.
- Bring-your-own API keys for external AI providers, off by default.

## Not tied to a milestone yet

- Off-site backups (today's backups are local only).
- SBOMs generated and attached to releases in CI.
- Tagged releases and a release process.
- Endpoints and UI to create and revoke API keys (the backend already
  accepts them).
