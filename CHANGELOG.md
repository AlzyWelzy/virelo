# Changelog

All notable changes to Virelo are recorded in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and Virelo uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Release candidates (`0.1.0-rc.1`) take their notes from the section of the
version they lead to.

## [Unreleased]

## [0.6.4] - release candidate

### Fixed

- CPU mode: llama.cpp ran one thread per CPU. Its threads wait for each other at every step, so any other busy
  process stalled them all: on the reference server, chat fell to 0.2 tokens/s next to a 4-CPU load and an agent
  run timed out after 45 minutes. It now uses half the CPUs (28 tokens/s under the same load; the agent test
  passed in 90 seconds); `VIRELO_LLM_THREADS` in `llm.env` changes it.
- Switching back to a mode used before (`install.sh --gpu` after `--cpu-only`, or the reverse) wrote a default
  `llm.env` for it instead of using the one kept aside when leaving it (`llm.env.gpu.bak`, `llm.env.cpu.bak`), so
  a changed model, context or thread count was silently dropped. The kept file is used again, and the installer
  names the file it keeps instead of printing `llm.env.*.bak`.

## [0.6.3] - 2026-12-13

### Changed

- One GPU of about 24 GB (L4, RTX 4090): a new install writes compact language-model settings (16k context,
  no CUDA graphs, at most 16 requests at once), so `gpt-oss-20b` fits next to embeddings, reranking, speech
  and ComfyUI. With the previous default (64k context) the embedding models could not start and the stack
  never became healthy. Existing `llm.env` files are not changed; the installer's warning now points to the
  settings ([GPU_SETUP.md](docs/GPU_SETUP.md#one-gpu)).

### Fixed

- `stack.sh up` and `install.sh` restarted services whose configuration files changed (such as `llm` after an
  edit to `llm.env`) only when every service became healthy. On one GPU, lowering the language model's memory
  share is what lets the embedding models start, so the change never took effect. The restart now also
  happens when start-up fails, and start-up is tried once more.
- Turning autocomplete off (or a machine left with one GPU) did not remove the `coder` container: it kept
  running and holding GPU memory. `stack.sh up` now removes it, like the other inactive profile's containers.
- The speech service tried each model once at start-up: a model that hit "CUDA out of memory" (on a GPU
  shared with the language model, while that restarts) stayed unloaded and the service unhealthy until it was
  restarted. It now tries again after 15 s, 30 s, 1, 2 and then every 5 minutes, each model on its own.
- `restore.sh` on another machine copied the old machine's group IDs onto `/srv/virelo/config`: where the
  `docker` group has another number, docker-group users could no longer read the configuration (`doctor.sh`
  and `stack.sh` without sudo failed). The directory keeps this machine's owner and mode now.
- `restore.sh` restored configuration files with their old file times, so services it does not stop (such as
  `llm`) kept running with the previous `llm.env` after the restore. The restored files now count as changed.
- `infrastructure/tests/durability.sh` restarted the worker with `compose up`, which could recreate the
  database and Temporal as well. It now starts the same container again, and takes the test to run as an
  argument.
- `infrastructure/tests/browser/run.sh` exited with an error after every check had passed when run without
  root: removing the seed files that containers had written as root failed, and the installer library's `-e`
  turned that into the exit status. The run now counts only failed checks, and cleans up through a container.

### Added

- End-to-end tests: `test_media_retry.py` (a 4-image job whose worker is killed after the first image ends
  with exactly four images and four images of usage; run through `durability.sh`) and `test_social_recover.py`
  (the `virelo-social-recover` schedule settles posts whose scheduler was lost and leaves a waiting one alone).

## [0.6.2] - 2026-12-13

### Fixed

- Coding IDE: Ctrl+S / ⌘S saves the text the editor shows. Pressed right after typing, it could save the file
  without the last keystrokes and leave the tab marked unsaved.
- Video editor: a file added to the timeline while another was still loading could stay unloaded (its clip
  showed "missing file" and its length was guessed) until the timeline changed again. A clip whose file is still
  loading now says "loading".
- `uninstall.sh --remove-images` removed nothing when run after `--purge-data` (the configuration it read the
  image list from was gone), and never removed the previous release's images kept for a rollback. It now reads
  the list from the configuration, or from the compose file's defaults when that is gone, adds every Virelo
  release image, and removes them before any data is deleted.
- `update.sh`: when git fails while fetching or checking out, the message says git runs as the checkout's owner
  and how to fix files that `sudo git ...` left owned by root (`sudo chown -R USER: CHECKOUT`). Before, the
  update stopped with only "error: cannot open '.git/FETCH_HEAD': Permission denied".

### Added

- `infrastructure/tests/browser/run.sh`: browser checks of the coding IDE (open, edit, save, run, changes,
  commit, history, terminal) and the video editor (clips, trim, crossfade, reorder, music, text, save, reload,
  draft render), at 1440 and 390 px, against the running stack.
- docs/models.md: Gemma 4 26B-A4B with image input (16k context on a 24 GB GPU; images through the gateway's
  OpenAI and Anthropic endpoints), tested live, as were agents and coding teams on Gemma 4 at 64k text only.

## [0.6.1] - 2026-12-13

### Changed

- PostgreSQL image `pgvector/pgvector:1.0.0-pg19-bookworm` (was 0.8.7). The `-bookworm` tag keeps the
  C library existing databases were created with (glibc 2.36), so no index needs rebuilding; pgvector's
  plain 1.0 tags moved to Debian trixie and would have caused a collation version mismatch. The extension's
  catalog version is not updated, so a rollback to 0.6.0 keeps working. HNSW iterative index scans are now on
  by default, which improves recall for Virelo's filtered vector searches.
- Images: traefik v3.8.1, haproxy 3.4.8 (recovery proxy), tecnativa/docker-socket-proxy v0.5.0,
  temporalio/ui 2.60.0, grafana 13.4.0, loki 3.7.11.
- Libraries: fastapi 0.166, temporalio 1.38, pydantic-ai-slim 2.80, anthropic 2.18.0, huggingface-hub 2.7,
  regex 2026.12.8, pypdf 7.3.1, boto3 1.44.23;
  Next.js 16.5.1 and TypeScript 7.0.2 in the web and admin apps (`@types/node` stays on 22, matching the
  `node:22-alpine` images).
- CI uses the same commit-pinned GitHub Actions as releases (checkout, setup-node and upload-artifact v7,
  setup-uv v10.4.2).

### Fixed

- The egress DNS relay closes its UDP socket when it cannot also listen on TCP (seen as a flaky unit test).
- `test_m2_flow.py` checks for the install's own chat model instead of `gpt-oss-20b`, so it passes on the CPU
  profile too.

## [0.6.0] - 2026-12-12

### Changed

- **Code sandboxes reach the internet only through the egress proxy** (`docs/CODING.md#internet-access`). A
  project with internet access gets its own internal Docker network (`virelo-sbx-net-<project id>`, a /28 from
  `VIRELO_SANDBOX_NET_POOL`, default `10.253.64.0/18`, with no address on the host side) shared only with the
  egress proxy. Sandboxes get `HTTPS_PROXY`/`HTTP_PROXY` and DNS through the proxy, which lets them reach any
  public address with `CONNECT` or plain `http://`, but never the LAN, the host, cloud metadata, Docker
  networks or another project, and never port 25 (`VIRELO_SANDBOX_BLOCKED_PORTS`). Sandbox DNS goes only to
  `VIRELO_SANDBOX_DNS`. Programs that ignore the proxy variables (raw sockets, `ssh`, `git@` remotes) no
  longer have a connection: use `https://` remotes. No host firewall rule is needed any more. Running
  sandboxes are recreated on their next use.
- The sandbox Docker socket proxy also allows network endpoints for `virelo-sbx-net-*` networks only.

### Added

- `VIRELO_CLIENT_IP_SOURCE` (`cloudflare`, `x-forwarded-for` or `direct`) and `VIRELO_TRUSTED_PROXIES`: where
  visitors' addresses for rate limits and the audit log come from (`docs/cloudflare-tunnel.md#client-ip`).
  `install.sh` picks `cloudflare` when `cloudflared` runs on the host and `x-forwarded-for` otherwise;
  `doctor.sh` warns when the value does not fit. Without the setting, `cloudflare` applies as before. Header
  values are used only when they are addresses.

### Fixed

- `virelo acp`: permission requests for edits now carry the proposed change, so editors show the diff before
  you allow it (Zed showed an empty card). Tested inside Zed 1.32 on Linux, local and remote agents
  (`docs/ZED_SETUP.md`).

## [0.5.1] - 2026-12-12

### Fixed

- `NO_PROXY` names every service. With `HTTPS_PROXY` pointing at the egress proxy, clients that honour it (the
  websockets library, even for `ws://`) sent internal traffic such as WebSockets to `traefik` to the proxy, which
  refused it. A unit test now checks the list against `compose.yaml`.

### Changed

- `update.sh` removes the images of releases older than the one a rollback would use, and warns before
  downloading when the data disk is already 85% full. On the reference server, updating to 0.5.0 left the 0.1.0
  images behind and pushed the disk past 90%, which pauses new jobs.

## [0.5.0] - 2026-12-11

### Added

- Coding teams (`docs/CODING_TEAMS.md`):
  - **Merge into your branch**: `POST /code/teams/{id}/merge`, `virelo team merge`, and a button in the team's
    window. A merge commit or one squashed commit, into the checked-out branch (only without uncommitted
    changes) or any other branch without touching the checkout. A conflict changes nothing.
  - **Models per role**: each task role, the planner, the reviewer and the integration session can use the local
    model or one of the workspace's external models (`models` when creating, `PUT /code/teams/{id}/models`,
    `virelo team new --model ROLE=MODEL`, `virelo team models`).
  - **Several attempts at one task**: `"attempts": 2` or `3` in the plan runs that many agents on the task at
    once; attempts that break the rules are dropped and the reviewer keeps the best of the rest
    (`coding.team.attempt.chosen`).
  - Migration `coding_05`.

### Changed

- Coding sessions: a checkpoint could miss an edit that kept the file's size and was made in the same second as
  the previous one (the copied git index lost its timestamp, so git trusted stale file metadata).

- Coding teams: when an agent's summary names files or code its branch does not have, the agent is shown the
  files as they are and asked once to make the changes; review fix rounds also show the files it changed. In a
  live run an agent reported an `add` function its branch did not contain, and failed the review twice.

### Security

- Egress: the api, worker and migrate containers no longer have any route out except the egress proxy. The
  backend network is internal, and a new internal `web` network joins Traefik to the services it routes to.
  Anything that skips Virelo's own address check (the model downloader, mail APIs, libraries that use
  `HTTPS_PROXY`) can only reach the hosts in `VIRELO_EGRESS_INFRA_HOSTS`. SMTP and administrator-allowed private
  hosts now go through the proxy, which also relays DNS for the internal networks. `doctor.sh` checks this
  (docs/security.md#egress-proxy).

### Fixed

- Background processes: a log part no longer grows past the rotation limit when one read brings in a lot of
  output at once (by up to 64 KB before).

- Model downloads with `aria2c` (the default when it is installed) go through the egress proxy: aria2c ignores
  `HTTPS_PROXY`, so with the api, worker and migrate cut off from the internet every such download failed
  (0.5.0-rc.4).
- Rolling back: `update.sh` prints `stack.sh down` as the first step, and UPGRADE_GUIDE.md explains it. Without
  it, rolling back from 0.5.0 to 0.4.0 can fail while the old version recreates the changed networks.

- The snapshot `update.sh` takes is tagged `pre-update` and kept (the last 3) instead of being pruned by the
  next backup the same day: on the test VM a retried update deleted the rollback point the first attempt
  printed.
- `update.sh` and `stack.sh up` recreate Docker networks whose settings changed (0.5.0 makes `backend`
  internal and gives `outbound` a fixed subnet). Docker Compose leaves such a network alone while containers
  use it and then cannot attach new ones, so the update to 0.5.0-rc.2 stopped half-way on a test VM. The stack
  is stopped once for this; data and volumes are kept. (rc.3 stopped silently after `down`, which had already removed the networks.)

- Release workflow: signing, SBOM attestation and checksum signing retry with backoff when Sigstore's
  transparency log fails, and one image's failure no longer cancels the others (0.5.0-rc.1 failed this way).

## [0.4.0] - 2026-12-10

### Added

- `virelo acp --remote` (`docs/ACP_INTEGRATION.md`, renamed from `ACP.md`): editors that speak ACP get the server's
  coding agent. ACP sessions are coding sessions on the server (new, list, load with replay, resume, close,
  cancel); the local command only relays, with the `virelo login` key; each turn's changes on the branch are
  shown in the editor.
- `virelo login`, `connect TOOL`, `disconnect`, `models`, `model use`, `status`, `test`, `workspace list|create|use`,
  `sessions`, `resume` and `cancel` (`docs/VIRELO_CLI.md`). The account key is kept in the system keychain like the
  models key, with the private config file as the fallback, and no command prints a key. `connect TOOL` also
  knows `claude`, `vscode` (the variables the Virelo extension reads) and `roo` (the values for its settings
  panel). `disconnect TOOL` undoes a tool's setup and keeps backups. The SDK client reads a key that
  `virelo login` saved in the keychain.
- Coding sessions (`docs/CODING_SESSIONS.md`): a coding agent on the server with its own conversation, git
  branch and worktree. Several can run at once on one project without touching each other or the project's
  checkout, and you can stop and pick one up later from any device. Each session has:
  - changes since the start, with a check for conflicts with the base branch;
  - checkpoints of the files (automatic before and after each of the agent's turns, and by hand), which can be
    restored and the restore undone;
  - pause and resume, fork (files and conversation), and archive and unarchive;
  - delete, which keeps the branch if you ask.

  Sessions nobody used for `VIRELO_CODING_SESSION_IDLE_DAYS` days (default 30) are archived every night.
  The IDE gets a Sessions tab, a session bar and `?session=` on every view. The file tree, editor, search, Run
  panel, git, terminal and code index all work on the session's worktree. Search by meaning keeps vectors
  per session and copies those of unchanged files. Migration `coding_03`.
- Project variables: environment variables for a project's commands, terminals and coding agent. They are
  encrypted at rest and never returned by the API, and secret values are masked in command output. Set them in
  Project settings → Variables or with `virelo env`.
- `virelo session` (`new`, `list`, `show`, `send`, `watch`, `stop`, `pause`, `resume`, `diff`, `checkpoints`,
  `checkpoint`, `restore`, `fork`, `rename`, `archive`, `unarchive`, `delete`), `virelo projects` and
  `virelo env`. The Python SDK gains `client.coding` (sync and asyncio).
- `infrastructure/tests/sdk-live.sh` runs the SDK's live tests against the server, in a throwaway container with
  a throwaway account.
- Background processes and previews (`docs/PREVIEWS.md`): start a dev server, watcher or database in a
  project's or session's sandbox and leave it running. You can read its output (secret values masked), stop
  it, and see the ports that listen in the sandbox and which process owns each. `virelo preview PROJECT PORT`
  opens a sandbox port on your own computer (for example `http://127.0.0.1:3000`) through the API over a
  WebSocket. Sandboxes still accept no inbound connections. The IDE gets a Processes panel, the coder agent
  gets `start_process`, `process_log`, `list_processes`, `list_ports` and `stop_process`, and the CLI gets
  `virelo process start|list|logs|stop` and `virelo ports`. Archiving or deleting a session stops its
  processes.
- Coding teams (`docs/CODING_TEAMS.md`): several coding agents on one goal. A planner splits the goal into up
  to 8 tasks (or you give them), each with a role, the files it owns and the tasks it waits for. Each task runs
  in its own session and branch, up to 4 at once. When it finishes, Virelo checks that it changed only files it
  owns, has a reviewer model read the diff, and merges it into the team's branch. Conflicts go to an integration
  agent, which must keep both sides. A QA agent and an optional QA command check the merged result. Failed
  tasks can be retried or approved by hand. Teams run as a durable job that picks up where it stopped after a
  restart. The IDE gets a Teams tab, the CLI gets `virelo team new|list|show|plan|start|watch|cancel|retry|approve|qa|delete`,
  and the SDK gets `client.coding.create_team(...)` and friends. Migration `coding_04`.

### Changed

- Coding teams: task and review prompts tell the agent to change the files itself with its tools. In a live
  run an agent answered a review with file contents for someone else to paste, and the task failed.
- The `coder` specialist gets 24 model requests and 32 tool calls per delegation when it works on a code
  project (other delegations keep 12 and 16), and the supervisor is told to delegate again when the coder stops
  before the task is done. A team's task agent could run out of steps while applying review notes.
- Coding teams: after 2 requests to put back files a task's agent does not own, Virelo puts them back itself
  (audited as `coding.team.restore`) and the rest of the task goes on to review, instead of failing the task.
- Coding teams: when QA does not pass, the QA agent gets one fix round with what failed, and QA runs again,
  before the team stops for you. The first report is kept with the team.
- `write_file` notes when the content it was given looks like a diff, and points to `apply_patch`. Models
  sometimes pass a diff to `write_file`, which writes the `+` markers into the file.
- A delegated run whose history grows past about 120,000 characters leaves out the oldest large tool outputs
  (the latest 4 are kept whole), so long runs stay within the model's context.
- `code_sessions (id, workspace_id)` is unique, so a team's sessions can be required to be in the team's
  workspace (composite foreign keys).
- Job hooks that run when a job ends can tell which job ended (`ending_job_id()`).
- The sandbox daemon's terminal takes a working directory and extra environment variables.
- The sandbox daemon has a relay endpoint for previews, limited by `SANDBOX_MAX_RELAYS` (default 64).

### Fixed

- `install.sh`, `update.sh`, `backup.sh` and `restore.sh` wait up to 15 minutes for the package lock
  (`VIRELO_APT_LOCK_TIMEOUT`) instead of failing when unattended-upgrades holds it, as it often does after boot.
- `update.sh` makes sure every image of the release in use is on the machine (downloading and verifying any
  that are missing) before it changes anything, so the rollback it prints cannot fail on a missing image.
- `virelo test` tries the chat request again (up to 3 times) when the connection to the gateway never opened, for example a TLS handshake timeout, and reads the model list through the same retrying helper as the other commands.
- Coding teams: a task whose branch has no changes is asked once to make them with its tools before it is
  taken as needing no change. In a live run an agent answered with the code instead of writing it, and the
  task was merged empty.
- Coding teams: the reviewer of a task that waited for others is told what those tasks merged (their agents'
  summaries), and is told it cannot open files and must decide from what it has. In a live run a reviewer
  refused a correct task with "We need to inspect app/mathutil.py", the file an earlier task had merged.
- Autocomplete: the `coder` model now runs on the second GPU, next to the media services, and ComfyUI keeps
  its memory free there (`COMFYUI_RESERVE_VRAM` 8 → 11 GB on an L4). On GPU 0 it did not start: the chat
  model's process uses ~0.75 GiB more than its 0.85 share, leaving 2.6 of the 3.3 GiB it needs. The chat
  model gets its full 0.90 share of GPU 0 back.
- Coding teams: a QA run that stopped before its verdict, while the QA command passed, is checked again instead
  of being sent to "fix" a working branch; a QA fix round that breaks a command which passed before it is
  undone (`coding.team.qa.undo`).
- `virelo connect`/`setup`: the model list is fetched up to three times when a request times out. A stalled
  request on the public route made `virelo setup openhands` fail in the live client tests.
- Coding agents' `apply_patch`: a patch whose paths carry `a/` and `b/` prefixes is applied only with the
  prefixes stripped. When that failed (for example a "new file" patch for a file that exists), the fallback
  without stripping created files such as `b/app/x.py`, which coding teams then had to put back.
- `infrastructure/tests/e2e.sh` passes `E2E_SKIP_LLM` into the test container, so `E2E_SKIP_LLM=1` skips the
  tests that need the language model as documented.
- Sandboxes without internet access had no loopback device under gVisor, so nothing in them could listen on or
  connect to `127.0.0.1` (dev servers, and tests that start a local server). They now keep a private loopback
  and are still off every network. Sandboxes made by an older sandbox daemon are recreated on their next use.
- The Python SDK depends on `websockets` (for `virelo preview`).
- Project variables can't be named `PROCS_ROOT`, `PROCS_DIR` or `PROCS_LOG_MAX`; the process helper uses them.
- CI runs the sandbox daemon's tests.

### Security

- Changing your password now also revokes all your API keys, as a password reset already did; the audit entry
  records how many.
- An API key can revoke only itself, not its owner's other keys.
- `virelo connect --print-key` and `virelo connect TOOL` (and `virelo setup`) never hand coding tools the
  account key or `VIRELO_API_KEY`: they need a "Models only" key, and ask for one or say how to make one.
- `virelo acp`'s search skips files reached through symlinks that point outside the project.
- The model gateway answers `429` with `Retry-After` to an address that sends too many wrong API keys
  (`VIRELO_GATEWAY_BAD_KEY_LIMIT`, 30 a minute), and its key cache now drops its oldest entries when full
  instead of emptying.
- Only `Bearer vk_...` headers skip the cross-site (Origin) check, on the API and the terminal WebSocket.

### Docs

- Developer guides in `docs/`: OpenAI Chat Completions, OpenAI Responses and Anthropic Messages compatibility;
  model compatibility; MCP integration; remote workspaces and persistent sessions; setup pages for Codex,
  Claude Code, Continue, Cline, Roo Code, Aider, JetBrains IDEs and Zed. All are linked from
  `docs/DEVELOPER_PLATFORM.md`.
- Renamed `docs/VSCODE.md` to `docs/VS_CODE_EXTENSION.md` and `docs/AUTOCOMPLETE.md` to
  `docs/FIM_AUTOCOMPLETE.md`.

## [0.3.0] - 2026-12-06

### Added

- Model gateway (`docs/MODEL_GATEWAY.md`): OpenAI- and Anthropic-compatible endpoints at `/v1` and `/anthropic`
  for IDEs, coding agents and SDKs. It covers Chat Completions, Responses, Completions, Messages (with
  count_tokens), embeddings, rerank and `/v1/ide/completions` for autocomplete, under stable model aliases
  (`virelo-coder`, `virelo-coder-fast`, `virelo-reasoner`, `virelo-general`, `virelo-embedding`,
  `virelo-reranker`). Admission is by priority (autocomplete first), with per-user slot caps and 503 +
  `Retry-After` instead of unbounded queues. Disconnecting cancels the generation. Every request is logged
  with tokens, timing and tool calls, never prompts or outputs, and gateway tokens count toward the daily
  allowance. The admin console gains a Model gateway page (aliases, 24-hour usage).
- Models-only (inference) API keys, refused by the rest of the API, and per-key expiry, allowed models and
  endpoints, requests per minute and tokens per day (`docs/API_KEY_SECURITY.md`).
- `virelo acp`: a coding agent for editors that speak the Agent Client Protocol (Zed, JetBrains IDEs, Neovim,
  Emacs; `docs/ACP_INTEGRATION.md`). It reads, searches and edits the project and runs commands, through the editor where
  the editor offers it. Edits show as diffs. Edits, commands and MCP tools ask permission first, and modes
  (ask, accept edits, read only) change that. Paths outside the project are refused, cancelling stops the turn,
  and stdio MCP servers from the editor are supported. The model runs on Virelo through the model gateway.
- `virelo connect`: saves a models key for the agent in the system keychain (or a user-only file where there is
  none), after checking it against the server.
- Autocomplete model (`docs/FIM_AUTOCOMPLETE.md`): `sudo ./install.sh --autocomplete` runs Qwen2.5-Coder-1.5B
  (FP8, chosen by benchmark) on GPU 0 next to the chat model, as the `virelo-autocomplete` alias. The chat
  model keeps its 64K context with a smaller share of GPU 0. It needs two GPUs. The gateway recognises the
  fill-in-the-middle format from the served model, and the formats include Mellum and Granite Code.
- VS Code extension (`extensions/vscode`, `docs/VS_CODE_EXTENSION.md`): inline code completion from the server's
  autocomplete model. It sends context from other open files and cancels as you type, and shows its state in the
  status bar. The key is kept in VS Code's secret storage. Each release attaches it as `virelo-<version>.vsix`.
- `virelo setup TOOL` (`docs/CODING_TOOLS.md`) writes the configuration for Claude Code, Codex, OpenCode, Kilo
  Code, Continue, Cline, Qwen Code, Aider and OpenHands. It backs up a file before changing it and changes only
  Virelo's part. No key goes into another tool's files: tools ask `virelo connect --print-key`, or read it
  from an environment variable that line fills from the keychain.
- Client compatibility tests (`infrastructure/tests/clients/clients.sh`): each coding tool, at a pinned version,
  runs in a throwaway container against the server's gateway on the same small bug-fixing task, configured by
  `virelo setup`. Roo Code, which has no command line, runs in a pinned VS Code through its extension API. The
  report counts passing runs and shows what the gateway recorded for each tool (`docs/CLIENT_COMPATIBILITY.md`).
- CI runs the Python SDK's lint and tests on Python 3.10 and 3.13.
- Codebase intelligence (`docs/CODEBASE_INTELLIGENCE.md`): a code index for each coding project, built with
  tree-sitter inside the project's sandbox (Python, JavaScript, TypeScript, Go, Rust, Java, C, C++, C#, Ruby,
  PHP and shell, plus Markdown sections and configuration keys). It records definitions, references and
  imports, updates only changed files, and answers a ranked repository map, symbol lookup, references, file
  dependencies, files affected by a change, related tests, duplicate definitions and an architecture summary.
  Search by meaning embeds code chunks with BGE-M3 (vectors only, kept in Postgres with row-level security),
  fuses them with name search and reranks the result. The coding agent gains `repo_map`,
  `search_code_by_meaning`, `find_symbol`, `find_references`, `file_dependencies` and `affected_files`, and the
  API gains `/api/workspaces/{id}/code/projects/{id}/index/*`. The sandbox image ships the tree-sitter wheels
  pinned by hash, and CI runs the indexer's tests.

### Fixed

- Autocomplete requests failed with 400 on vLLM, which accepts at most four stop strings; special tokens were
  dropped from the output, so the format's markers could not stop generation either.
- Codex could not use the gateway: vLLM refused its namespaced tools and its web search tool with 400. The
  gateway now passes namespaced tools to the model as functions and gives calls their namespace back. Tools
  that only OpenAI's servers can run are left out (`docs/MODEL_GATEWAY.md`, Responses API differences).
- A Responses request that set `reasoning` without an effort (Codex sends `{"summary": "auto"}`) ran without
  the alias's default effort.
- Codex's file-editing tool (`apply_patch`, a freeform tool) could not be used: the gateway now passes freeform
  tools to the model as functions with one text argument and returns the call as a `custom_tool_call`, and
  `virelo setup codex` gives Codex a catalog entry for the model, so Codex offers the tool and knows the
  context window. Codex passed 3 of 3 test runs instead of 1 of 3.
- Projects with internet access could not resolve names (and git clones failed with "could not resolve") on
  networks that drop DNS over UDP to the configured resolvers. The sandbox's DNS forwarder now asks over TCP
  when UDP gets no answer, and prefers TCP for a while afterwards.
- Reading a project file that contains U+2028, U+2029 or U+0085 failed ("gave no answer"): the backend split
  the helper's reply at those characters. The agent's `read_file` now numbers lines as editors do.

## [0.2.0] - 2026-12-06

### Added

- Qwen3-ASR-1.7B as an optional speech-to-text engine (Apache-2.0, 30 languages), in the speech service's
  Qwen worker. Install `qwen3-asr-1.7b` from the model catalog, then choose it per job (Studio → Transcribe →
  *Speech recognition*, or `engine: "qwen3"` on `speech.transcribe`) or as the default (`VIRELO_ASR_ENGINE=qwen3`). Whisper stays the default and
  transcribes instead whenever Qwen3-ASR cannot (not installed, no GPU memory, busy, unsupported language);
  the result's provenance records the engine that ran and why. On public test clips it halved Whisper's
  word error rate in Hindi (18.1 % vs 37.1 %) and was better in English, German and Chinese. Subtitle cues
  come from voice activity detection. See `docs/models.md`.
- An example Community Hub index on the project's GitHub Pages (`gh-pages` branch:
  `https://alzywelzy.github.io/virelo/hub/index.json`) with one signed CC0 package, and two opt-in end-to-end
  tests against public test endpoints (`VIRELO_E2E_EXTERNAL=1`): a signed webhook delivered to webhook.site,
  and an install from the example index.
- `docs/MANUAL_TESTING.md`: every feature, where to find it and how to check it by hand.
- `infrastructure/inference/eval`: the ASR comparison also runs through the speech service with either
  engine (`asr_eval.py service whisper|qwen3`).
- Point-in-time recovery of the databases. PostgreSQL archives its changes continuously (at least every 5
  minutes) and `backup.sh` takes a base backup on every run, so `sudo ./restore.sh --pitr "<time>"` can roll
  all databases back to any moment of the last 3 days (`VIRELO_PITR_KEEP_DAYS`), keeping the replaced data
  directory until you delete it. `backup.sh --verify-pitr` (also in the weekly restore test) replays the
  archive into a throwaway database; `doctor.sh` checks archiving; `infrastructure/tests/pitr.sh` tests the
  whole cycle. `VIRELO_PITR=false` turns it off. Files, configuration and secrets are not rolled back.
- Egress proxy (`egress` service, `virelo-egress`): every outbound connection to an address a user, agent or
  outside server chooses (fetch_url, webhooks, automation, Hub, link previews, social, OIDC, GitHub, external
  AI) now leaves through a container that is not on any network with internal services, which checks the
  address again. Fails closed. `VIRELO_EGRESS_BLOCKED_NETS` and `VIRELO_EGRESS_ALLOW_LAN` adjust it.

### Changed

- `speech.transcribe` transcribes once and builds the `.srt` and `.vtt` files from that transcript,
  instead of transcribing three times.
- Voice-profile checks always transcribe with Whisper, whatever the default engine.
- The postgres service runs with WAL archiving on and mounts `backups/pitr`; updating restarts PostgreSQL
  once.

### Fixed

- Traefik's own metrics (per-router request counts, runtime statistics) were readable by anyone at `/metrics`
  on the public site. They now have an internal entrypoint that no port publishes; Prometheus scrapes
  `traefik:8082`.
- `doctor.sh` run without root warned "backups are on this machine only" although an off-site copy was set up
  (the secrets directory is root-only). It now recognises the off-site copy from its last-success stamp.
- `restore.sh` installs `restic` when it is missing, so restoring onto a new machine needs no extra step
  (`install.sh` installs it too). `docs/DISASTER_RECOVERY.md` now says that an SFTP off-site repository also
  needs root's SSH key on the new machine.
- An update that changed a mounted configuration file (Prometheus's scrape list, alert rules, the SearXNG,
  Loki, Tempo or Traefik-side settings) left the running service on the old file, because Docker Compose
  recreates containers only when their compose definition changes. `stack.sh up` (so `update.sh`,
  `restore.sh` and the boot service) and `install.sh` now restart every service with a mounted file newer
  than its container's start. The installer no longer rewrites settings files whose values did not change.
- Temporal's server metrics were never exposed, so the `temporal` Prometheus target was always down. The
  server now serves them on the internal network.

## [0.1.0] - 2026-12-05

First public version: milestones M1 to M7.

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

### Added (milestones M2 to M7)

- Knowledge bases: resumable chunked uploads, document parsing, BGE-M3
  embeddings and bge-reranker-v2-m3 on GPU 1, hybrid search with cited
  answers; background jobs with per-resource queues and local daily quotas.
- Research: a self-hosted SearXNG and a sandboxed headless browser as agent
  tools; seven specialist agents with hard delegation limits.
- Media on GPU 1 (ComfyUI and a speech service): FLUX.1-schnell and
  Qwen-Image generation, FLUX.2 klein editing, Real-ESRGAN upscaling, Wan 2.2
  text- and image-to-video, Whisper large-v3-turbo transcription with
  subtitles, Kokoro text to speech; provenance and lineage on every output;
  the Studio page.
- Video editor rendering with FFmpeg: timeline, trims, transitions, audio
  ducking, burned or soft subtitles, 13 platform presets, brand kits and
  templates; a `renders_per_day` quota.
- Custom agents and departments built from a tool registry with risk levels
  and approvals; an evaluation lab.
- Coding: code projects in gVisor sandboxes, file and git API, terminal,
  optional GitHub, a coding specialist and an IDE page.
- Visual automations on Temporal with triggers, approvals and secrets.
- Social publishing to Mastodon, Bluesky, LinkedIn, X, Facebook Pages,
  Instagram, YouTube and TikTok, with scheduling, approvals and limits; every
  platform is off until configured.
- Community Hub: signed `.vpkg` packages (agents, automations, templates,
  brand kits, prompt libraries, knowledge), import with preview, trust on
  first use, static HTTPS indexes.
- Identity: OIDC single sign-on and passkeys; collaboration: comments,
  notifications, shared conversations, data export and import, account
  deletion with a grace period.
- Developer platform: webhooks and events, an MCP server, SDKs and a CLI.
- Operations: health checks, incidents, guarded automatic restarts through
  a recovery service, an alert webhook, Tempo tracing; admin console pages for
  models, capacity, jobs, usage and quotas.
- Off-site backups: `backup.sh --offsite-setup` copies every snapshot to a
  second restic repository (SFTP, S3-compatible, B2, REST server, rclone);
  `backup.sh --verify --offsite` and `restore.sh --offsite`.
- CI runs every row-level security test in `tests/sql/`.
- Voices with Qwen3-TTS (Apache-2.0): nine preset speakers with style
  instructions, voice design from a description, and voice cloning only from
  a voice profile with recorded consent (typed and optionally spoken), checked
  by a `voice.prepare` job; cloned audio is marked as synthetic in its
  provenance. The worker loads on demand and asks an idle ComfyUI to free GPU
  memory first.
- Bring-your-own keys for external AI providers (OpenAI-compatible, OpenAI,
  Anthropic, Google, Mistral, OpenRouter): off until an administrator
  switches them on; keys stored encrypted and never returned; private
  addresses refused unless allowed; a one-time acknowledgement per user; a
  model menu per conversation and a workspace default; usage recorded per
  model.
- Gemma 4 26B-A4B (Apache-2.0, AWQ INT4) in the model catalog as an optional
  alternative chat model, benchmarked against gpt-oss-20b on one L4, with its
  `llm.env` settings in `docs/models.md`. gpt-oss-20b stays the default.
- `infrastructure/inference/qcheck.py`: a quick quality check for a chat
  model (tool loop, JSON, arithmetic, logic, format, translation, long-context
  lookup).
- ComfyUI gives its cached models back to the system after 15 minutes without
  jobs (`COMFYUI_IDLE_FREE_MINUTES`, 0 = never). It used to hold about 20 GB
  of RAM indefinitely after a video job; the first image after an idle period
  now takes about 14 s longer while the model reloads.
- CPU mode verified end to end (chat with tools, knowledge base, agents) on
  a CPU-mode stack run beside the GPU install with the new
  `infrastructure/tests/cpu-stack.sh`; the default CPU model is benchmarked.
  New CPU installs turn the model's thinking off (`--reasoning off`), which
  makes answers 10–100 times faster on a CPU.
- `infrastructure/inference/eval/`: a speech and search model comparison on
  public test sets, run beside a live install. Results in
  `MODEL_REGISTRY.md`: Qwen3-ASR-1.7B transcribes better than Whisper
  (Hindi word error rate 18.8 % vs 37.1 %) and is a candidate replacement;
  BGE-M3 and bge-reranker-v2-m3 stay, as Qwen3-Embedding-0.6B retrieves
  worse and Qwen3-Reranker-0.6B, slightly better, cannot run on TEI.
- `infrastructure/tests/cpu-stack.sh` can run a release's signed images
  (`VIRELO_CPU_TEST_RELEASE`), verified and pulled with the installer's code.

### Security (pre-launch hardening)

- Failed sign-ins are limited per email address and network (10 per 10
  minutes) with a per-address ceiling (50), so failures from elsewhere can't
  lock the owner out.
- A password reset also revokes the account's API keys.
- The admin email outbox no longer shows message bodies, reset links or setup
  links once an email provider is configured; invitation setup links are then
  emailed instead of shown.
- Accounts without a password (passkey-only or SSO-only) can delete
  themselves after re-authenticating with a passkey or a fresh SSO sign-in.
- Only owners (and installation admins) can change or remove owner
  memberships, now also enforced by row-level security (`harden_identity_01`).
- Turning off TOTP and removing the last passkey at once can no longer leave
  an administrator without a second factor.
- Incoming-webhook tokens are no longer written to the access log; automation
  templates redact secrets and have size limits.
- Only workspace owners and admins decide approvals for high-risk tool calls
  and automation steps, also enforced by row-level security
  (`harden_content_02`).
- Outgoing URLs (webhooks, automation HTTP steps, the ops alert webhook,
  social servers) must use https unless the host is on the local network;
  stored public `http://` webhooks are switched off with a reason.
- `POST /jobs` and automation job steps share one allowlist of directly
  startable kinds; members can no longer start workspace exports or imports
  that way.
- Deleted files are removed from knowledge search at once.
- Webhook tokens are redacted from traces as well as logs; FFmpeg only reads
  local files of known formats (also in the speech service).

### Added (hardening)

- History retention: automation runs, decided approvals and agent invocations
  older than 90 days are deleted nightly; administrators can change the period
  (0 keeps everything). The audit log is never touched.

### Fixed

- `install.sh --use-release` and `update.sh --use-release`: model downloads
  stopped with "unknown flag: --no-build" (`docker compose run` has no such
  flag). Found by testing 0.1.0-rc.1.
- CPU mode: the embedding and reranking services were OOM-killed in a loop at
  start-up (warming up at 8,192 tokens needs more than their 6 GB limit), so
  a CPU install never became healthy. They now accept up to 2,048 tokens.
- CPU mode: the chat history budget now follows llama.cpp's context size
  (`meta.n_ctx`); before, Virelo assumed 8,192 tokens whatever
  `VIRELO_LLM_MAX_LEN` said.
- Pre-launch hardening: workspace membership races, last-owner removal, files
  left behind by deleted workspaces, TOTP codes reusable within their window,
  email header injection, chat runs left active after a cancelled workflow,
  conversations longer than the model's context, 500s on invalid stored
  values, long media jobs without heartbeats, double job admission, social post
  edits by members of approval workspaces (500), hub apply/discard returning
  404 to viewers, and many admin-script option and locking edge cases.
- Pre-launch hardening, round 2: duplicate social publishing under
  concurrency, the posting gap ignored for posts due together, posts stuck in
  "publishing", platform text counted in the wrong units, media inputs read
  into memory, duplicate images and speech files on retried jobs, font files left behind,
  terminal limits counting dead sessions, duplicate automation runs on
  retried webhook deliveries (`Idempotency-Key`), abandoned chunked uploads,
  upload completion re-reading the whole file, account-deletion races (500s),
  `restore.sh latest` picking another host's backup, and `backup.sh` asking
  before `--offsite-remove`.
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
- Qwen3-TTS generation failed on GPU: PyTorch sent a matmul to a Triton
  kernel that needs a C compiler at runtime; the speech image now sets
  `TORCH_DISABLE_NATIVE_JIT=1`.
- The speech service reserved too little GPU memory for long Qwen3-TTS
  requests (5.3 GB estimated, 6.4 GB measured): it now reserves 6.5 GB.
- `doctor.sh` reported the one-shot `sandbox-image` job as failed; one-shot
  jobs now pass when they exit 0, and a failed migration is reported.
- `inactive_profile_services` sorted in the locale's order before `comm`,
  which compares bytes; both now use the C locale.

### Removed

- The SaaS design the project started from: billing (Razorpay, Stripe,
  Paddle), plans, subscription credits, Keycloak and a central account
  system. See [FOSS_CONVERSION_GAP_REPORT.md](FOSS_CONVERSION_GAP_REPORT.md).

[Unreleased]: https://github.com/AlzyWelzy/virelo/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/AlzyWelzy/virelo/releases/tag/v0.4.0
[0.3.0]: https://github.com/AlzyWelzy/virelo/releases/tag/v0.3.0
[0.2.0]: https://github.com/AlzyWelzy/virelo/releases/tag/v0.2.0
[0.1.0]: https://github.com/AlzyWelzy/virelo/releases/tag/v0.1.0
