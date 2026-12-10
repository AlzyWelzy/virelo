# Developer platform: SDKs, CLI and MCP

Virelo's web app uses the same REST API that is available to you (see [API_REFERENCE.md](API_REFERENCE.md)).
This page covers the clients that ship in this repository and the MCP endpoint for AI assistants:

| Component | Where | For |
|-----------|-------|-----|
| Python SDK and `virelo` CLI | [`sdk/python`](../sdk/python/README.md) | scripts, notebooks, back-end services, the terminal |
| TypeScript SDK | [`sdk/typescript`](../sdk/typescript/README.md) | Node.js, Deno, Bun, browsers, edge runtimes |
| MCP server | `https://<your server>/api/mcp` | AI assistants and agents that speak the Model Context Protocol |
| Webhooks | [WEBHOOKS.md](WEBHOOKS.md) | being notified when something happens in a workspace |

Every client talks only to your own installation. There is no Virelo cloud and no telemetry.

## API keys

All three authenticate with a personal API key:

1. In the web app, open **Settings → API keys** and create a key (or `POST /api/auth/api-keys` while signed
   in). The key (`vk_…`) is shown once.
2. Send it as `Authorization: Bearer vk_…`.

A key acts as its user. It sees only the workspaces that user belongs to, with the same role in each, and
counts against the same local quotas. Every database query runs under row-level security as that user, so a
key can never reach another workspace's data, whatever the client sends. Keys cannot create other keys.
Revoke a key in the same settings page; it stops working at once. If the account is suspended, all its
keys stop working.

## Python SDK and CLI

```bash
pip install ./sdk/python          # from a checkout of the repository
export VIRELO_BASE_URL=https://virelo.example.org
export VIRELO_API_KEY=vk_...
```

```python
from virelo import Client

with Client() as v:
    print(v.chat.ask("What changed in the handbook this week?").answer)
    asset = v.assets.upload("report.pdf")                     # chunked + resumable above 64 MB
    col = v.knowledge.create_collection("Reports")
    doc = v.knowledge.add_document(col.id, asset_id=asset.id)
    v.jobs.wait(doc.job_id)
    for hit in v.knowledge.search("quarterly revenue", k=3):
        print(hit.citation, hit.text[:80])
```

- `Client` (sync) and `AsyncClient` (asyncio) have the same methods: `workspaces`, `conversations`,
  `runs`, `chat` (`ask`, `stream`, `send`), `assets`, `jobs`, `knowledge`, `webhooks`, `events`, and
  `coding` (projects, sessions, checkpoints and project variables: [CODING_SESSIONS.md](CODING_SESSIONS.md);
  background processes, ports and previews: [PREVIEWS.md](PREVIEWS.md); teams: [CODING_TEAMS.md](CODING_TEAMS.md)).
- Chat streaming uses Server-Sent Events and resumes after a dropped connection.
- Rate limits (429), unavailable services (502/503/504) and network errors are retried with backoff.
  Requests that are not safe to repeat are retried only when the server refused them before doing any work.
- Errors are typed: `NotFoundError` (404, also for workspaces you are not in), `PermissionDeniedError`,
  `RateLimitError` (rate limits and quotas), and so on, all deriving from `VireloError`.

The `virelo` command line is in the same package:

```bash
virelo login https://virelo.example.org      # checks a Full API key and keeps it in the system keychain
virelo chat "Summarise the latest uploads"   # streams the answer; without a message: interactive
virelo upload notes.md --collection <id> --wait
virelo search "fog signal code" -k 3
virelo jobs list --status running
virelo jobs wait <job-id>                    # exit code 0 only if the job succeeded
virelo connect https://virelo.example.org    # a models key for editors, kept in the system keychain
virelo connect claude                        # set up a coding tool or editor (docs/VIRELO_CLI.md, docs/CODING_TOOLS.md)
virelo status                                # server, account, keys (never shown), default model, tools
virelo test                                  # end-to-end check with a short answer from the model
virelo acp                                   # the coding agent editors start (docs/ACP_INTEGRATION.md)
virelo session new PROJECT "Fix the parser" --prompt "..."   # an agent on its own branch (docs/CODING_SESSIONS.md)
virelo session diff SESSION                  # what it changed; also send, watch, checkpoint, restore, fork…
virelo env set PROJECT API_TOKEN             # a project variable, typed hidden or piped on stdin
virelo process start PROJECT -n web -- npm run dev   # a dev server in the sandbox (docs/PREVIEWS.md)
virelo preview PROJECT 3000                  # open it at http://127.0.0.1:3000; also: virelo ports, process logs
virelo team new PROJECT "Items" --goal "..." --wait   # several agents on one goal (docs/CODING_TEAMS.md)
```

`--json` gives machine-readable output. Signing in, connecting tools, models, workspaces, `sessions`, `resume`
and `cancel` are described in [VIRELO_CLI.md](VIRELO_CLI.md). See [the SDK README](../sdk/python/README.md) for every method
and option.

## TypeScript SDK

ESM only, built on `fetch`, no runtime dependencies, Node.js 20.3 or newer.

```bash
npm install ./sdk/typescript
```

```ts
import { Virelo } from "virelo";

const v = new Virelo({ baseUrl: "https://virelo.example.org", apiKey: process.env.VIRELO_API_KEY });
const stream = await v.chat.stream("Write a haiku about the sea");
for await (const ev of stream) if (ev.type === "text") process.stdout.write(ev.delta);

const job = await v.jobs.submit("image.generate", { prompt: "a lighthouse at dawn" });
await v.jobs.wait(job.id);
```

Results are the API's own JSON shapes (snake_case), fully typed. See
[the SDK README](../sdk/typescript/README.md).

Do not ship an API key to a browser for other people: anyone who has the key acts as you. In the browser,
use the SDK only for your own tools, or call your own back end instead.

## Verifying webhooks with the SDKs

```python
from virelo.webhooks import construct_event   # raises WebhookSignatureError

event = construct_event(raw_body, headers["Virelo-Signature"], secret)
```

```ts
import { constructWebhookEvent } from "virelo";   // throws WebhookSignatureError

const event = await constructWebhookEvent(await req.text(), req.headers.get("Virelo-Signature"), secret);
```

Both check the HMAC-SHA256 signature in constant time and refuse timestamps more than 5 minutes old. The
`tolerance` (Python) and `toleranceSec` (TypeScript) options change that window; `0` turns the check off,
which you should only do in tests. The scheme is described in [WEBHOOKS.md](WEBHOOKS.md).

## MCP server

`/api/mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server (Streamable HTTP transport,
official `mcp` Python SDK). An MCP-capable assistant can search your knowledge base, read your files, ask
Virelo's own assistant and run jobs, all as the API key's user.

### Connecting a client

Claude Code:

```bash
claude mcp add --transport http virelo https://virelo.example.org/api/mcp \
  --header "Authorization: Bearer vk_..."
```

Clients that read an `.mcp.json`-style file:

```json
{
  "mcpServers": {
    "virelo": {
      "type": "http",
      "url": "https://virelo.example.org/api/mcp",
      "headers": { "Authorization": "Bearer vk_..." }
    }
  }
}
```

Any client that supports Streamable HTTP with a custom `Authorization` header works. A quick check with
curl:

```bash
curl -s https://virelo.example.org/api/mcp \
  -H "Authorization: Bearer $VIRELO_API_KEY" \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

### Tools

| Tool | Arguments | Result |
|------|-----------|--------|
| `list_workspaces` | none | The user's workspaces and their role in each |
| `search_knowledge` | `query`, `workspace_id?`, `collection_ids?`, `k?` (1–50, default 8) | Passages with citation, score and source |
| `list_assets` | `workspace_id?`, `kind?`, `query?`, `limit?` (1–200) | Files, newest first |
| `get_asset_text` | `asset_id`, `max_chars?` (up to 200,000) | Extracted text of a document (PDF, DOCX, PPTX, XLSX, HTML, Markdown, text…), up to 50 MB files |
| `chat` | `message`, `workspace_id?`, `conversation_id?`, `wait_seconds?` (5–600, default 180) | One turn with Virelo's assistant, run durably on the server: `answer`, `status`, `conversation_id`, `run_id`. If the run is still going when the wait ends, `status` is `running` and the answer appears in the conversation later. |
| `list_job_kinds` | none | Job kinds with their input JSON schema |
| `submit_job` | `kind`, `input?`, `workspace_id?`, `priority?` | The new job (its `id`) |
| `job_status` | `job_id` | Status, progress (0–1), output and error |

Without `workspace_id`, tools use the user's first workspace. Errors from the API (not found, a viewer
trying to write, quota exceeded…) come back as MCP tool errors with the same message.

### Security model

- **API keys only.** The endpoint rejects requests without `Authorization: Bearer vk_…` with `401` before
  the MCP layer sees them. Browser session cookies are not accepted, so a web page cannot drive the endpoint
  through a signed-in browser. For that reason the MCP SDK's DNS-rebinding Host check is not needed and is
  turned off (it would otherwise have to know the public host name).
- **Same rules as the REST API.** Each tool calls the same code as the corresponding REST endpoint, as the
  key's user. Workspace roles, quotas and row-level security apply unchanged. A workspace the user is not
  in looks the same as one that does not exist. Superadmin keys get no extra data access here.
- **Rate limit**: 240 MCP requests per minute per user (Valkey), on top of the API's own limits.
- **Stateless**: every request is self-contained, so several API processes can serve the endpoint without
  sticky sessions. Long `chat` waits hold one request open; the run itself continues even if the client
  disconnects.

### Operator notes

There is nothing to configure: the endpoint is part of the API container and is served through Traefik
with the rest of `/api`. To disable it for everyone, block `/api/mcp` in your reverse proxy. To stop one
person using it, revoke their API keys.

## Workspace events API

The event log behind webhooks can also be polled:

```bash
curl -s "https://virelo.example.org/api/workspaces/$WS/events?type=job.*&limit=20" \
  -H "Authorization: Bearer $VIRELO_API_KEY"
```

`v.events.list(...)` in both SDKs wraps it. Every member of a workspace, viewers included, can read its
events. Events are kept for 30 days.
