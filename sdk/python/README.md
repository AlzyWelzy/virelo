# Virelo Python SDK and CLI

Python client and `virelo` command line for [Virelo](https://github.com/AlzyWelzy/virelo), the free,
self-hosted AI operating system. It talks to your own installation only. There is no Virelo cloud, no
telemetry and no account other than the one on your server.

- Sync (`virelo.Client`) and asyncio (`virelo.AsyncClient`) clients with the same methods.
- Typed results (dataclasses; the full response stays in `.raw`).
- Streaming chat over Server-Sent Events, with automatic resume after a dropped connection.
- Uploads of any size: one request up to 64 MB, resumable chunked upload above that.
- Jobs (submit, list, wait), knowledge base and search, webhooks, workspace events.
- Retries with backoff for rate limits, unavailable services and network failures. Only requests that
  are safe to repeat are retried after reaching the server.
- `virelo.webhooks.construct_event()` to verify webhook signatures.

Requires Python 3.10 or newer. Dependencies: `httpx` and `typer`.

## Install

From a checkout of the Virelo repository:

```bash
pip install ./sdk/python
```

## Authenticate

Create an API key in the web app under **Settings → API keys** (or `POST /api/auth/api-keys`). The key acts
as you: it sees your workspaces and is limited by your role and quotas.

```bash
export VIRELO_BASE_URL=https://virelo.example.org
export VIRELO_API_KEY=vk_...
```

Or pass `base_url=` and `api_key=` to the client, or run `virelo login` once (the key is then read from the
system keychain).

## Quick start

```python
from virelo import Client

with Client() as v:                      # reads VIRELO_BASE_URL / VIRELO_API_KEY
    print([w.name for w in v.workspaces.list()])

    # One question, complete answer
    result = v.chat.ask("What is 1234.5 * 987.25?")
    print(result.answer)

    # Streaming
    stream = v.chat.stream("Write a haiku about the sea")
    for ev in stream:
        if ev.type == "text":
            print(ev.delta, end="", flush=True)
    print("\nstatus:", stream.run.status, "conversation:", stream.conversation_id)

    # Continue the same conversation
    v.chat.ask("Now one about mountains", conversation_id=stream.conversation_id)
```

Most methods take an optional `workspace_id`. Without one, the client uses `Client(workspace_id=...)`,
then `VIRELO_WORKSPACE`, then your first workspace.

### Files

```python
asset = v.assets.upload("report.pdf")                   # path, bytes or binary file object
big = v.assets.upload("video.mp4", on_progress=lambda sent, total: print(sent, "/", total))
data = v.assets.download(asset.id)                       # bytes
v.assets.download(asset.id, "copy.pdf")                  # streamed to disk
```

If a chunked upload is interrupted, `v.assets.resume_upload(upload_id, "video.mp4")` sends only the
missing parts.

### Knowledge base and search

```python
col = v.knowledge.create_collection("Handbook")
doc = v.knowledge.add_document(col.id, asset_id=asset.id)   # or url="https://..."
v.jobs.wait(doc.job_id)                                      # indexing is a background job
for hit in v.knowledge.search("How many days of leave?", k=5):
    print(hit.citation, hit.score, hit.text[:100])
```

### Jobs

```python
job = v.jobs.submit("image.generate", {"prompt": "a lighthouse at dawn"})
job = v.jobs.wait(job.id, timeout=600)                  # TimeoutError if still running
print(job.status, job.output)
print([k.kind for k in v.jobs.kinds()])
```

### Webhooks

```python
hook = v.webhooks.create("https://example.com/virelo-hook", ["job.*", "knowledge.document.*"])
print(hook.secret)      # shown once: store it
v.webhooks.ping(hook.id)
for d in v.webhooks.deliveries(hook.id):
    print(d.event_type, d.status, d.response_status)
```

Verify incoming deliveries in your receiver:

```python
from virelo.webhooks import WebhookSignatureError, construct_event

def handle(raw_body: bytes, headers) -> None:
    try:
        event = construct_event(raw_body, headers["Virelo-Signature"], SECRET)
    except WebhookSignatureError:
        ...  # respond 400
    if event.type == "job.succeeded":
        print(event.data["job_id"])
```

See `docs/WEBHOOKS.md` in the Virelo repository for the event catalogue and the signature scheme.

### Async

```python
import asyncio
from virelo import AsyncClient

async def main() -> None:
    async with AsyncClient() as v:
        stream = await v.chat.stream("Hello")
        async for ev in stream:
            if ev.type == "text":
                print(ev.delta, end="")
        job = await v.jobs.wait(some_job_id)

asyncio.run(main())
```

### Errors

All errors derive from `virelo.VireloError`. API errors carry `.status`, `.code` and the server's
message: `AuthenticationError` (401), `PermissionDeniedError` (403), `NotFoundError` (404, also for
workspaces you are not a member of), `ConflictError` (409), `ValidationError` (400/422),
`RateLimitError` (429, rate limits and local quotas) and `ServerError` (5xx). `APIConnectionError` means the
server could not be reached.

## Command line

```bash
virelo login https://virelo.example.org     # asks for a Full API key, checks it, keeps it in the system keychain
virelo status                           # server, account, models key (never shown), default model, tools set up
virelo test                             # end-to-end check, with a short answer from the model
virelo workspace create "Side project" --use
virelo whoami
virelo workspaces
virelo chat "Summarise the latest uploads"      # streams the answer
virelo chat -c <conversation-id> "And in French?"
virelo chat                             # interactive session
echo "Explain this log" | virelo chat
virelo upload notes.md big-video.mp4 --collection <collection-id> --wait
virelo search "fog signal code" -k 3
virelo jobs list --status running
virelo jobs submit knowledge.ingest --input '{"document_id": "..."}' --wait
virelo jobs wait <job-id>               # exit code 0 only if it succeeded (3 on timeout)
virelo connect https://virelo.example.org   # saves a "Models only" key in the system keychain
virelo connect --status                 # tests the saved connection
virelo connect codex                    # configure a tool: claude, codex, vscode, continue, aider, cline, roo, ...
virelo disconnect codex                 # undo it (backups are kept); `virelo disconnect` removes both keys
virelo models                           # the aliases your key can use
virelo model use virelo-reasoner        # the default model for tools and `virelo acp`
virelo acp                              # coding agent for editors that speak ACP (docs/ACP_INTEGRATION.md)
virelo connect --print-key              # the saved models key, for tools that ask a command for it (never the account key)
virelo sessions                         # coding sessions across the workspace's projects
virelo resume SESSION                   # continue one; `virelo cancel ID` stops a turn, team, job or chat turn
virelo session new PROJECT "Fix the parser" --prompt "..."   # an agent on its own branch (docs/CODING_SESSIONS.md)
virelo process start PROJECT -n web -- npm run dev           # a dev server in the sandbox (docs/PREVIEWS.md)
virelo preview PROJECT 3000                                  # open it on this computer
virelo team new PROJECT "Items" --goal "..." --wait          # several agents on one goal (docs/CODING_TEAMS.md)
```

`--json` prints machine-readable output. Global options: `--base-url`, `--api-key`, `--workspace` (or the
`VIRELO_*` environment variables). The config file location can be changed with `VIRELO_CONFIG`. Signing in
and connecting tools are described in [docs/VIRELO_CLI.md](../../docs/VIRELO_CLI.md). `virelo configure` still works and does
the same as `virelo login`.

## Development

```bash
cd sdk/python
uv sync
uv run pytest -q
# Against a real server (creates a conversation, a small file and a webhook in your first workspace):
VIRELO_LIVE_BASE_URL=https://virelo.example.org VIRELO_LIVE_API_KEY=vk_... uv run pytest tests/test_live.py -q
# The ACP agent against a real model (a "Models only" key; edits a project in a temporary folder):
VIRELO_LIVE_BASE_URL=https://virelo.example.org VIRELO_LIVE_INFERENCE_KEY=vk_... uv run pytest tests/test_acp_live.py -q
```

## Licence

GNU AGPL-3.0-or-later, like the rest of Virelo.
