# Code projects

Each workspace can hold **code projects**. A project is a git working tree that
lives on the server. You edit it in a browser IDE (Monaco) and run it in a
terminal (xterm). The **coder** specialist can also read, change, test and
commit it from a chat.

Every command runs in an isolated, per-project **sandbox**: a gVisor container
started by `sandboxd`. Neither the API nor the worker can reach Docker. They
ask `sandboxd`, and `sandboxd` reaches Docker only through a filtering socket
proxy.

GitHub is optional and off by default. Each user connects with their own
fine-grained personal access token, and can then clone private repositories,
push branches and open pull requests.

## What users get

- **Projects page** (`/w/<workspace>/code`). Lists the workspace's projects
  and creates new ones in one of three ways:
  - empty (`git init`);
  - from a template (`python`, `node` or `static-web`);
  - cloned from a public `https://` git URL, or from a GitHub repository
    through the user's token.

  Creating a project runs the `coding.init` job. The page shows its progress.
- **IDE** (`/w/<workspace>/code/<project>`):
  - file tree, tabs and the Monaco editor;
  - saves with conflict detection (a stale SHA-256 is refused);
  - diff view, and a *Changes* panel (git status, diff, commit, branches,
    checkout);
  - project-wide search, a *Run* panel with history, and an interactive
    terminal;
  - an *Ask the coder* button that opens a chat with the project attached;
  - **sessions**: an agent on its own branch and copy of the files, several at once, with checkpoints, fork
    and archive ([CODING_SESSIONS.md](CODING_SESSIONS.md));
  - project **variables** for commands and terminals, secret values masked in output
    ([CODING_SESSIONS.md](CODING_SESSIONS.md#project-variables));
  - **background processes** (dev servers, watchers) with their output, the ports they open, and
    `virelo preview` to open a port on your own computer ([PREVIEWS.md](PREVIEWS.md)).

  The Monaco and xterm assets are served by Virelo itself
  (`apps/web/scripts/copy-monaco.mjs` copies them into `public/monaco`). No
  CDN is involved.
- **Chats.** A conversation can have one project attached (the code icon in the
  chat header). The `coder` specialist then works on that project with these
  tools:
  - reading: `list_files`, `read_file`, `search_code`, `git_status`,
    `git_diff`, and the code index's `repo_map`, `search_code_by_meaning`,
    `find_symbol`, `find_references`, `file_dependencies` and
    `affected_files` ([CODEBASE_INTELLIGENCE.md](CODEBASE_INTELLIGENCE.md));
  - writing: `write_file`, `apply_patch`, `run_command`, `git_commit`,
    `git_branch`.

  The tools check the caller's role on every call and are audited as
  `coding.agent.<tool>`.
- **GitHub** (Settings → GitHub, and the GitHub dialog in the IDE):
  - connect with a token;
  - link a project to `owner/repo`;
  - push the current branch (the `coding.push` job);
  - list and open pull requests.

### Roles

| Workspace role  | Can do |
|-----------------|--------|
| viewer          | Browse files, diffs and git history. No terminal, no commands, no writes, cannot attach projects to chats. |
| member (editor) | Everything a viewer can, plus edit files, run commands, use the terminal, commit, push and open PRs, and create and delete projects. |
| owner / admin   | Everything a member can, plus change the project's **trust settings**. |

Projects in workspaces you do not belong to answer `404`, the same as a project
that does not exist.

### Trust settings (per project, owners and admins only)

- **Internet access** (`settings.network`, off by default). The sandbox gets
  its own internal network, shared only with the
  [egress proxy](security.md#egress-proxy), and reaches the internet only
  through that proxy (see [Internet access](#internet-access) below). It can
  reach any public address, but not your LAN, the host or anything of
  Virelo's. This also needs the administrator switch
  `VIRELO_CODING_ALLOW_NETWORK=true`. Without that switch the setting cannot be
  turned on, and a project that has it set still runs offline.
- **Command policy** (`settings.command_policy`):
  - `open` (default): any command, and the terminal is available.
  - `allowlist`: only the programs in `allowed_commands`, with no shell syntax
    (`; & | < > $ ( ) { } \`` and newlines are refused), and no terminal.
  - `off`: no commands; files and git only.

  Changing the policy (or the network setting) stops the sandbox, which closes
  open terminals.

  The policy applies to the Run panel, the terminal and the coder's
  `run_command`. **It is a guard-rail, not a security boundary.** An allowed
  program such as `python` or `npm` can run anything. The sandbox limits apply
  whatever the policy.

### Internet access

A project with internet access gets its own Docker network,
`virelo-sbx-net-<project id>`. sandboxd creates it the first time the
project's sandbox or a clone/push needs it, from the pool
`VIRELO_SANDBOX_NET_POOL` (default `10.253.64.0/18`, one `/28` per project).
The network is internal, and the host side of its bridge has no address. The
only other member is the egress proxy, which sandboxd connects to it at the
subnet's second address. The reaper removes the network when no sandbox uses
it any more, and deleting the project removes it at once.

Inside the sandbox:

- `HTTPS_PROXY`, `HTTP_PROXY` (and the lower-case forms, `YARN_*_PROXY` and
  `NODE_USE_ENV_PROXY=1`) point at the proxy. `NO_PROXY` covers
  `localhost`, so local dev servers are reached directly.
- Names resolve through the proxy's DNS relay, which asks only the public
  resolvers in `VIRELO_SANDBOX_DNS`.

The proxy knows sandbox clients by their address in the pool. For them it:

- accepts `CONNECT host:port` (https and other TLS) and plain `http://`
  requests (one request per connection);
- resolves the name itself and connects only to public addresses: never
  private (LAN) ranges, loopback, link-local or cloud metadata, the Docker
  networks or another project's network, whatever header the client sends;
- refuses the ports in `VIRELO_SANDBOX_BLOCKED_PORTS` (default `25`, so a
  sandbox cannot send mail directly);
- logs each connection's destination, size and duration, never its contents.

If the egress proxy is recreated (an update), sandboxd connects it to the
project network again on the next use.

## Architecture

```
browser ──HTTP/WS──> api ──HTTP/WS (bearer token)──> sandboxd ──HTTP──> sandbox-socket-proxy ──> docker.sock
                     worker ──────────────────────┘     │                (allowlist of endpoints, names, mounts)
                     (coding.* jobs, coder tools)       └─ /projects/<project id>  (bind-mounted into the sandbox)

per project:  virelo-sbx-<project id>   gVisor (runsc), uid 10001, read-only rootfs, no network
                                        (or, if allowed, virelo-sbx-net-<project id>: an internal
                                        network shared only with the egress proxy), /workspace = the project
```

- **`services/sandboxd`** is a small FastAPI service. Only the `api` and
  `worker` containers can reach it, on the internal `virelo_sandbox` network,
  and only with the bearer token in `secrets/sandboxd.token`. Its jobs:
  - create, stop and remove the per-project sandboxes, and reap idle ones;
  - run commands (`exec`) and terminals (`tty`, a WebSocket);
  - run file operations (`vfs`);
  - run git transport (`clone`, `push`) in short-lived git containers.

  It validates every container spec it builds before sending it (runtime, user,
  mounts, capabilities, network, limits). A bug in the spec builder therefore
  cannot start a weaker container.
- **`sandbox-socket-proxy`** (wollomatic/socket-proxy) is the only component
  that sees `docker.sock`. It accepts requests only from `sandboxd`, on the
  internal `virelo_sandbox_docker` network. It allows only:
  - `_ping`;
  - container create, start, stop, kill, exec, inspect and delete, for
    `virelo-sbx-*` names only;
  - exec start, resize and inspect;
  - listing networks, and inspect, connect, disconnect and delete for
    `virelo-sbx-net-*` networks only, plus network create;
  - bind mounts from `$VIRELO_DATA_DIR/projects` only.

  Images, volumes, other networks, `/containers/<other>` and everything else
  are refused.
- **`services/sandbox-image`** is the image the sandboxes run (Debian, with
  Python, Node, git, build tools and ripgrep). It contains:
  - `vfs.py`: the in-sandbox file helper. It confines every path to
    `/workspace`, refuses `.git/` and symlink escapes, and writes atomically
    with optimistic SHA-256 checks.
  - `dnsfwd.py`: a DNS forwarder for networked sandboxes. It forwards to the
    egress proxy's DNS relay, which sends sandbox queries only to the
    configured public resolvers (`VIRELO_SANDBOX_DNS`), so Docker's embedded
    DNS cannot be used to look up Virelo's service names. When no upstream
    answers over UDP it asks over TCP, so it also works on networks that drop
    DNS over UDP.
  - `askpass.sh`: lets git read the push token from the environment of a single
    command.
  - the project templates.
- **Backend.**
  - `virelo.services.sandbox`: the `sandboxd` client and the command policy.
  - `virelo.services.coding`: file, search, run and git operations.
  - `virelo.services.github`: the token store and the GitHub API.
  - `virelo.api.routers.coding`: the HTTP API.
  - `virelo.jobs.handlers.coding`: the jobs `coding.init` and `coding.push`.
  - `virelo.agents.coding_tools`: the coder's tools.
  - `virelo.db.models_coding`: the models.
- **Data.**
  - Project files live in `$VIRELO_DATA_DIR/projects/<project id>`, owned by
    10001, mode 750.
  - Project metadata lives in Postgres:
    - `code_projects`;
    - `code_conversation_projects`, which links chats to projects (its foreign
      key includes the workspace, so a chat can only use a project of its own
      workspace);
    - `git_credentials`, one row per user and provider.

  All three tables have RLS. Projects follow workspace roles, and a
  credential is visible only to its own user. The migration is `coding_01`.

## Sandbox limits

Each sandbox has these limits by default. The `VIRELO_*` settings go in `.env`.
The plain `SANDBOX_*` ones are sandboxd environment variables that `compose.yaml`
does not pass through: set them for the `sandboxd` service in a
`compose.override.yaml`. `services/sandboxd/app/config.py` lists them all.

| Limit | Default | Setting |
|---|---|---|
| CPUs | 2 | `VIRELO_SANDBOX_CPUS` |
| Memory (no swap) | 2048 MB | `VIRELO_SANDBOX_MEMORY_MB` |
| Processes | 512 | `VIRELO_SANDBOX_PIDS` |
| Project disk quota | 5120 MB (checked before and during every command; a runaway writer gets its sandbox stopped) | `VIRELO_SANDBOX_DISK_MB` |
| Largest file | 1024 MB (`RLIMIT_FSIZE`) | `SANDBOX_FILE_MB` |
| `/tmp`, `/home/dev` | 512 MB and 256 MB tmpfs | `SANDBOX_TMP_MB`, `SANDBOX_HOME_MB` |
| Command wall clock | up to 30 min (Run panel default 2 min, the coder at most 2 min) | `SANDBOX_EXEC_TIMEOUT_MAX_S` |
| Output kept per command | 1 MB | `SANDBOX_MAX_OUTPUT_BYTES` |
| Terminal session | 8 h | `SANDBOX_TTY_MAX_S` |
| Open terminals per person | 4 (each open terminal refreshes its entry every 30 s; one not refreshed for 2 min, for example after an API restart, stops counting, and at the limit the count is checked against the terminals the sandboxes actually have open) | — |
| Idle sandbox stopped after | 30 min | `VIRELO_SANDBOX_IDLE_S` |
| Running sandboxes | 8 (the least recently used idle one is stopped to make room; a sandbox whose only activity is terminals nobody has typed in for 20 min counts as idle then) | `VIRELO_SANDBOX_MAX_RUNNING`, `SANDBOX_TTY_IDLE_S` |
| File shown in the editor | the first ~900 KB (larger files are marked truncated) | — |

Every sandbox also gets the following:

- the `runsc` runtime;
- user 10001:10001;
- a read-only root filesystem;
- `CapDrop: ALL` and `no-new-privileges`;
- no devices and no extra hosts;
- network `none`, or the project's own network if the project allows it;
- one bind mount: its own project directory at `/workspace`.

The Docker socket is never mounted into a sandbox, and neither is any other
host path.

When a sandbox hits its memory limit, gVisor stops the whole sandbox. The
command reports `killed: "out of memory"`, and the next command gets a fresh
sandbox. The files on `/workspace` are kept.

## Operating it

- `install.sh` does the following:
  - installs gVisor and registers `runsc` with Docker;
  - creates `$VIRELO_DATA_DIR/projects` (10001:10001, mode 750);
  - generates `secrets/sandboxd.token` (root:10001, mode 640).

  `docker compose build` builds `virelo/sandbox-dev:local` (the
  `sandbox-image` service, which exits at once) and `virelo/sandboxd:local`.
- **Turning things on.** Set these in `.env`, then run `docker compose up -d`:
  - `VIRELO_CODING_ALLOW_NETWORK=true` lets owners and admins give projects
    internet access.
  - `VIRELO_GITHUB_ENABLED=true` turns on the GitHub integration.
    `VIRELO_GITHUB_API_URL` points it at another GitHub API (GitHub
    Enterprise); it defaults to `https://api.github.com`.
- **Project cap.** A workspace can hold at most 50 projects. A user's quota
  `max_code_projects` changes the cap for workspaces that user creates
  projects in.
- **Firewall.** No host firewall rules are needed for networked sandboxes:
  they have no route out except the egress proxy (see
  [Internet access](#internet-access)).
- **Backups.** Include `$VIRELO_DATA_DIR/projects` in your backups. Deleting a
  project deletes its directory and its sandbox.
- **Troubleshooting.**
  - `docker compose logs sandboxd sandbox-socket-proxy`.
  - `docker ps --filter name=virelo-sbx-` lists the running sandboxes.
  - A request refused by the proxy shows up as `403` in its log. It usually
    means a container name, an API path or a bind mount was not on the allow
    list.

## Security notes

| Threat | Mitigation |
|---|---|
| Code escaping its sandbox | gVisor user-space kernel; non-root; read-only rootfs; `CapDrop ALL`; `no-new-privileges`; no devices; CPU, memory, pids, disk, file size and time limits; sandboxd re-validates every spec. |
| sandboxd compromised | It holds no Docker socket. The proxy lets it touch only `virelo-sbx-*` containers and `virelo-sbx-net-*` networks, and bind-mount only project directories. It cannot pull images, create volumes, or inspect other containers. (The proxy filters paths, not request bodies, so the container and network settings themselves are checked by sandboxd: a compromised sandboxd is a serious incident.) |
| One project reaching another | Separate containers, mounts and directories. No network by default. Each networked project has its own internal network; the proxy refuses every private and internal address, including the other project networks. sandboxd refuses a project whose container is labelled with another workspace. |
| Sandbox reaching Virelo's services, the host or the LAN | Sandboxes never join `backend`, `sandbox` or other internal networks. A networked sandbox's network is internal and has no address on the host side, so the only thing it can reach is the egress proxy, which connects to public addresses only. Its DNS goes only to public resolvers. |
| Path traversal | `check_path` in the API, and `vfs.py` in the sandbox: paths are resolved under `/workspace` symlinks that lead outside it are refused, `..` and `.git/` are refused, and a leading `/` means the project root. Arguments are passed as `--opt=value`, so a path cannot be read as an option. |
| Git hooks and config tricks | Git runs with `core.hooksPath=/dev/null`, no credential helper, `protocol.allow=never` except `https`, and no redirects. Push runs in a separate container that mounts the project read-only and fetches from it. |
| SSRF through clone URLs | Only `https://` URLs without credentials are accepted. IP literals, single-label names and `.local`/`.internal`/`.lan`/`.home.arpa` names are refused. The host is resolved inside the git container, every address must be public, and git is pinned to those addresses (`http.curloptResolve`), so DNS rebinding cannot redirect it. |
| GitHub token theft | The token is encrypted with AES-GCM (purpose `git-credential:<user>:github`). It is never returned by the API, never logged, and never written to the project or the git config. It reaches only the final push command, as an environment variable read by `askpass.sh`, and is masked in any output. Only its owner's RLS policy can read the row. |
| Prompt injection through code | The coder is told to treat file contents and command output as data. Its tools have the user's own rights and no more: viewers get read-only tools, and the command policy and sandbox apply. Every tool call is audited. |
| Cross-site WebSocket hijacking (terminal) | The terminal WebSocket checks `Origin` against the site's own origin. It authenticates with the session cookie, needs the editor role and the `open` command policy, and is audited. |
| Reaching a sandbox from outside (previews) | Sandboxes have no inbound network. A preview is a byte pipe the API opens through sandboxd (`docker exec` of a relay to `127.0.0.1:PORT` inside the sandbox), only for editors, only when the command policy is not `off`, with the same Origin check (or an API key), rate limited and audited. Nothing is published on a host port, and the project's pages are never served from Virelo's own origin ([PREVIEWS.md](PREVIEWS.md#what-works-and-what-doesnt)). |

### Audit actions

The API, the coder's tools and the jobs record these actions:

- projects: `coding.project.create`, `coding.project.settings`,
  `coding.project.delete`, `coding.init`;
- files: `coding.file.write`, `coding.file.delete`, `coding.file.mkdir`,
  `coding.file.move`;
- commands: `coding.command.run`, `coding.terminal.open`,
  `coding.sandbox.stop`;
- background processes and previews: `coding.process.start`, `coding.process.stop`,
  `coding.forward.open` ([PREVIEWS.md](PREVIEWS.md));
- git: `coding.git.commit`, `coding.git.branch`, `coding.git.checkout`;
- GitHub: `coding.github.connect`, `coding.github.disconnect`,
  `coding.github.push`, `coding.push`, `coding.github.pull_request`;
- chats and the coder: `coding.conversation.attach`, `coding.agent.<tool>`.

The audit row is written when the action is accepted, before it runs.

### Known limits

- A networked sandbox reaches the internet only through the proxy: programs
  that ignore `HTTPS_PROXY`/`HTTP_PROXY` (raw sockets, `ssh`, `git@` remotes,
  UDP other than DNS, Java without `-Dhttps.proxyHost`) have no connection.
  Use `https://` remotes.
- The `allowlist` command policy is not a sandbox boundary (see above).
- Memory accounting is per sandbox (gVisor runs in one cgroup). A command that
  exhausts memory stops the whole sandbox, including an open terminal.

## API

All routes are under `/api` and use the session cookie, like the rest of the
API.

| Method | Path | Notes |
|---|---|---|
| GET | `/code/config` | `{network_allowed, github_enabled, templates, command_policies, default_settings}` |
| GET, POST | `/workspaces/{ws}/code/projects` | POST `{name, description?, source: {type: empty\|template\|git, template?, url?, branch?, depth?, github?}}` starts the `coding.init` job and returns `201`. `github: true` clones with the user's token |
| GET, PATCH, DELETE | `/code/projects/{id}` | GET includes `role` and `last_job`. PATCH `{name?, description?, github_repo?, settings?}`; `settings` needs owner or admin |
| GET | `/code/projects/{id}/sandbox` | Sandbox status |
| POST | `/code/projects/{id}/sandbox/stop` | Stops the sandbox |
| GET | `/code/projects/{id}/tree?path=&depth=` | File tree (`depth` 1 to 12, default 6) |
| GET, DELETE | `/code/projects/{id}/file?path=` | Read or delete one file |
| PUT | `/code/projects/{id}/file` | `{path, content, expect_sha256?, create_only?}`; a stale hash answers `409` |
| POST | `/code/projects/{id}/mkdir` | `{path}` |
| POST | `/code/projects/{id}/move` | `{src, dst}` |
| POST | `/code/projects/{id}/search` | `{query, path?, regex?, ignore_case?, globs?, limit?}` |
| POST | `/code/projects/{id}/run` | `{command, timeout_s?}` (default 120 s, at most 1800). Rate limited to 120 per minute per user; obeys the command policy |
| POST, GET | `/code/projects/{id}/index…` | The code index: see [CODEBASE_INTELLIGENCE.md](CODEBASE_INTELLIGENCE.md#api). Viewers may use it |
| GET | `/code/projects/{id}/git/status` | |
| GET | `/code/projects/{id}/git/diff?path=&staged=` | |
| GET | `/code/projects/{id}/git/show?path=&ref=HEAD` | File content at a ref |
| GET | `/code/projects/{id}/git/log?limit=30` | |
| GET | `/code/projects/{id}/git/branches` | |
| POST | `/code/projects/{id}/git/commit` | `{message, paths?}`; `409` when there is nothing to commit |
| POST | `/code/projects/{id}/git/branch` | `{name, checkout?, start?}` |
| POST | `/code/projects/{id}/git/checkout` | `{branch}` |
| WS | `/code/projects/{id}/terminal?cols=&rows=` | Binary frames carry terminal I/O. The text frame `{"type":"resize","cols":…,"rows":…}` resizes the terminal. Errors arrive as `{"type":"error","message"}` before the socket closes |
| GET, PUT | `/conversations/{cid}/project` | PUT `{project_id \| null}` attaches or detaches a project |
| GET, PUT, DELETE | `/code/github` | PUT `{token}` checks the token with GitHub and stores it encrypted (rate limited to 10 per 10 minutes). GET returns `{enabled, connected, login, token_hint, connected_at, last_used_at}`, never the token |
| GET | `/code/github/repos?q=` | Repositories the token can access |
| POST | `/code/projects/{id}/github/push` | `{branch?, repo?}` starts the `coding.push` job and answers `202`. It defaults to the current branch and the linked repository |
| GET, POST | `/code/projects/{id}/github/pulls` | POST `{title, body?, head?, base?, draft?}` |

Background processes, ports and the preview WebSocket (`/processes`, `/ports`, `/forward`) are listed in
[PREVIEWS.md](PREVIEWS.md#api).

Sessions and project variables have their own routes: see [CODING_SESSIONS.md](CODING_SESSIONS.md#api). Every
route above that works on files, search, the index, commands, git or the terminal also takes `?session=<id>`
to work on that session's worktree instead of the project's checkout.

Errors use the usual `{detail}` shape. The status codes mean:

- `400`: invalid path or branch;
- `403`: the role or the command policy does not allow it;
- `404`: not found, or not one of your workspaces;
- `409`: conflict, or nothing to commit;
- `413`: too large;
- `422`: validation error;
- `429`: rate limited;
- `502` or `503`: the sandbox runtime failed.

## Testing

- **Backend unit tests**: `tests/unit/test_coding_*.py`. Run them with the
  usual `uv run pytest tests/unit -q`.
- **RLS**: `tests/sql/rls_coding.sql`. Run it with `psql` as the app role
  against a migrated database, the same way as the other `tests/sql` files.
- **End to end**: `infrastructure/tests/e2e.sh tests/e2e/test_coding.py`. It
  needs the full stack, including sandboxd and gVisor. The test covers:
  - files and path traversal;
  - sandbox isolation;
  - git;
  - trust settings;
  - the terminal;
  - the viewer's read-only access;
  - cross-workspace isolation;
  - attaching a project to a chat, and the audit;
  - GitHub when it is switched off;
  - deleting a project;
  - the coder agent (skipped with `E2E_SKIP_LLM=1`).
- **sandboxd unit tests** run against a fake Docker:
  `cd services/sandboxd && pip install -r requirements-test.txt && pytest -q tests --ignore=tests/live`.
  Alternatively, build the `test` target:
  `docker build --target test -t sandboxd-test services/sandboxd && docker run --rm sandboxd-test`.
  For the in-sandbox helpers: `cd services/sandbox-image && pytest -q tests`.

### Testing sandboxd on a host

`services/sandboxd/tests/live/run-on-host.sh` runs the live tests against real
Docker and gVisor. It uses a throwaway stack named `vdev-coding-*` (override
with `NAME=`) that shares nothing with a running Virelo:

- its own networks, volume, socket proxy, sandboxd and images;
- no published ports;
- no sudo;
- everything removed afterwards (`KEEP=1` keeps it).

The host needs Docker with the `runsc` runtime registered. Set
`NETWORK_TESTS=0` to skip the tests that need internet access (clone, egress).
The live tests check:

- gVisor, non-root and the read-only rootfs;
- no network by default;
- isolation between sandboxes, and internet only through the egress proxy
  (public addresses, plain `http://` and `https://`, no LAN, host, metadata
  or loopback, no port 25, no internal DNS names);
- memory, process, CPU, wall-clock, output, disk-quota, file-size and `/tmp`
  limits;
- that sandboxd refuses escape attempts (privileged, host network, extra
  mounts, other runtimes);
- the token requirement;
- the proxy allow list;
- public clone and URL refusal;
- the terminal, idle reaping and the file helper.
