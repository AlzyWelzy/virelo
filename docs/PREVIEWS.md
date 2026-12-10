# Background processes and previews

Some programs keep running instead of finishing: a dev server, a file watcher, a database. In a
[code project](CODING.md), or one of its [coding sessions](CODING_SESSIONS.md), you can:

- **start a background process**: it keeps running after the call returns;
- read its **output** and **stop** it;
- see the **ports** that something listens on in the sandbox;
- **preview** a port on your own computer with `virelo preview`. For example, the project's dev server opens at
  `http://127.0.0.1:3000` in your browser, while it runs in the sandbox on the server.

The coder agent can do the same with its tools (`start_process`, `process_log`, `list_processes`, `list_ports`,
`stop_process`).

## Using it

### In the browser

In the IDE, open the **Processes** panel at the bottom:

- **Start**: type a command, e.g. `npm run dev -- --port 3000` or `python3 -m http.server 8000`. You can also give it a short
  name.
- The list shows each process and its state: running, stopped, or the exit code. Pick one to see its output,
  which refreshes every two seconds while it runs. **Stop** ends it and everything it started.
- **Ports** lists the ports something listens on, the process behind each, and the `virelo preview` command
  to open it on your computer, with a copy button.

In a session (`?session=<id>`), the panel shows the session's processes. They run in the session's worktree.

### From the command line

`pip install virelo`, then `virelo login` (see [VIRELO_CLI.md](VIRELO_CLI.md)):

```bash
virelo process start PROJECT --name web -- npm run dev -- --port 3000
virelo process list PROJECT
virelo process logs PROJECT PROCESS_ID --follow
virelo ports PROJECT
virelo preview PROJECT 3000            # then open http://127.0.0.1:3000
virelo process stop PROJECT PROCESS_ID
```

Each command also takes `--session SESSION_ID`.

`virelo preview PROJECT PORT` keeps running until you press Ctrl+C. It has these options:

- `--local-port N`: listen on another port on your computer. `0` picks any free port.
- `--host`: the address to listen on. It defaults to `127.0.0.1`, so only your computer can connect. Use
  `0.0.0.0` only if you mean to let other machines on your network in.
- `--verbose`: print each connection.

The command first checks that you may open previews of the project. It warns you if nothing listens on the port
yet, or if the server listens only on an address it cannot reach.

From Python:

```python
import asyncio, virelo
from virelo.preview import Forwarder

c = virelo.Client()
p = c.coding.start_process(project_id, "npm run dev -- --port 3000", name="web")
print(c.coding.process_log(project_id, p.id)["log"])
fwd = Forwarder(c.coding.forward_url(project_id, 3000), c.api_key)
asyncio.run(fwd.serve("127.0.0.1", 3000))
```

## What works and what doesn't

- **Bind the server to `0.0.0.0` or `127.0.0.1`.** Many dev servers listen on `localhost` by default, which is
  fine. A server bound only to the sandbox's network interface can't be reached. `virelo ports` and the panel
  mark such a port as not forwardable.
- **Anything that speaks TCP works**: HTTP, WebSockets (hot reload included), gRPC, or a database client
  connecting to a database in the sandbox.
- **Your browser talks to `127.0.0.1`**, so pages that build absolute URLs from the host they're served on work
  unchanged. Cookies set by the dev server belong to `127.0.0.1:PORT` on your computer, not to Virelo.
- **Every connection the browser opens** gets its own WebSocket through Virelo. Latency is your round trip to the
  server plus a little, so a page with hundreds of small files loads more slowly than it would locally.
- **No preview URL in the browser.** Serving a project's web app under Virelo's own address would run the
  project's code in Virelo's origin. A page from the project could then act as the signed-in user. A separate
  preview domain avoids that, but it needs wildcard DNS and TLS that a default install does not have. It is not
  built yet.

## Limits

| Limit | Value |
|---|---|
| Running processes per project (all sessions together) | 10. Finished ones are kept for their output, the 20 most recent. |
| Output kept per process | The last 2–4 MB: the log is rotated at 2 MB and the previous part is kept. |
| Output returned per request | 512 KB from the end (the panel shows the last 128 KB) |
| Starting processes | 30 per minute per person |
| Preview connections | 600 per minute per person; 64 open at once per server (`SANDBOX_MAX_RELAYS`) |
| A preview connection | Up to 8 hours (`SANDBOX_TTY_MAX_S`) |

A background process lives as long as the sandbox. The sandbox stops in these cases, and its processes end
with it:

- nothing has used it for 30 minutes (`VIRELO_SANDBOX_IDLE_S`);
- the server needs room for another sandbox;
- it runs out of memory;
- someone stops it;
- an owner or admin changes the project's internet access or command policy.

These all count as use of the sandbox:

- traffic through a preview;
- the Processes panel while it is open in a tab in the foreground;
- commands, the terminal and the agent.

A process that ended with the sandbox shows as `ended` without an exit code. Start it again when you need it.

Archiving or deleting a session stops its processes. Ports belong to the whole sandbox: all sessions of a
project share it, so two sessions cannot both listen on port 3000. The panel and `virelo ports` show which
process owns each port.

## Roles and policy

- **Viewers** can list processes and ports and read the output, with secret values masked as in command
  output. They can't start or stop processes or open previews.
- **Members, admins and owners** can do everything above.
- The project's **command policy** applies:
  - `off`: no processes and no previews;
  - `allowlist`: only listed commands, without shell operators;
  - `open`: anything.
- Processes get the project's [variables](CODING_SESSIONS.md#project-variables).
- Audited: `coding.process.start`, `coding.process.stop` and `coding.forward.open`. A preview is audited once
  per person, project and port per hour, not once per connection. The agent's calls are audited as
  `coding.agent.start_process` and `coding.agent.stop_process`.

## How it works

- **Processes.** A small helper runs inside the sandbox (`services/sandbox-image/procs.py`):
  - It starts each command with `bash -lc`, detached in its own session and process group, under a supervisor
    that writes the output to a log and records the exit code.
  - Stopping sends SIGTERM to the whole process group, then SIGKILL after 5 seconds.
  - The state lives in the repository's `.git/virelo/procs`, so it never appears among the project's files.
  - The supervisor's process id is recorded with its start time. After the sandbox restarts, an id that now
    belongs to another process is not mistaken for the old one.
- **Which process belongs where.** The API lists, reads and stops only the processes whose working directory
  is the checkout asked about: the project's own, or one session's worktree. Process ids are checked against
  that list before anything is read or signalled.
- **Ports** come from `/proc/net/tcp` and `/proc/net/tcp6` inside the sandbox. Each listening socket is matched
  to its process group through `/proc/<pid>/fd`.
- **Previews.** Sandboxes have no inbound network at all. A preview connection runs through three hops:
  1. `virelo preview` → the API's WebSocket `/api/code/projects/{id}/forward?port=`. It authenticates with an
     API key (or the session cookie and a same-site Origin), and checks the role and the policy.
  2. The API → sandboxd's `/v1/projects/{id}/relay?port=` (internal network, sandboxd token).
  3. sandboxd → a `docker exec` of `procs.py relay PORT` in the sandbox. The relay connects to `127.0.0.1:PORT`
     (then `[::1]`) and copies bytes both ways.

  The bytes travel in binary WebSocket frames. When nothing listens on the port, a text frame
  `{"type": "error", "message"}` reports it, and the connection closes.

## API

All routes are under `/api` and take `?session=<id>` to work on a session's worktree.

| Method | Path | Notes |
|---|---|---|
| GET | `/code/projects/{id}/processes` | The processes, newest first: `{id, name, command, cwd, running, exit_code, stopped, started_at, ended_at, log_bytes}`. Viewers too |
| POST | `/code/projects/{id}/processes` | `{command, name?}` → `201` and the process. Writers; obeys the command policy (`403`); `409` at 10 running; 30 per minute |
| GET | `/code/projects/{id}/processes/{pid}/log?tail=` | `{log, truncated, process}`. `tail` is in bytes, default 64 KB, at most 512 KB. Secret values are masked |
| POST | `/code/projects/{id}/processes/{pid}/stop` | `{stopped, process}`. `stopped` is false if it was not running |
| GET | `/code/projects/{id}/ports` | `[{port, addresses, reachable, process: {id, name} \| null, mine}]`. `mine`: the process belongs to this checkout |
| POST | `/code/projects/{id}/forward` | `{port}` → the port's entry and `listening`. Writers; `403` when the policy is `off`. Audited |
| WS | `/code/projects/{id}/forward?port=` | One TCP connection to the port, as binary frames. `Authorization: Bearer vk_…`, or the session cookie with a same-site `Origin` |

The SDK has `client.coding.processes`, `start_process`, `process_log`, `stop_process`, `ports`,
`check_forward` and `forward_url`, sync and asyncio, and `virelo.preview.Forwarder`.

## Testing

- `services/sandbox-image/tests/test_procs.py` runs the helper itself on Linux. It covers:
  - start, output, stop of a whole process group, and exit codes;
  - the running limit, log rotation and the tail;
  - processes by checkout, and a restart not reviving a process;
  - ports and the relay against a real HTTP server.
- `services/sandboxd/tests/test_api.py` covers the relay endpoint: bytes both ways, nothing listening, and the
  limits.
- Backend unit tests:
  - `test_coding_procs.py`: each checkout sees only its own processes, the command policy, masking, ports;
  - `test_coding_tools.py`: the agent's tools.
- `sdk/python/tests/test_previews.py` covers the client, the CLI, and the forwarder against a fake WebSocket
  server.
- `backend/tests/e2e/test_previews.py` runs against the live stack under gVisor:
  - a dev server in the background and its masked output;
  - ports, an HTTP exchange through the forward WebSocket, and a large reply;
  - nothing listening, the Origin check, viewers and other workspaces;
  - session processes kept apart and stopped on archive;
  - the command policy, stopping, and the audit records.
- `sdk/python/tests/test_coding_live.py::test_preview_forwards_a_dev_server` forwards a real dev server
  through the API with an API key (`infrastructure/tests/sdk-live.sh`).
