# Model gateway

The model gateway lets editors, coding agents, scripts and SDKs use the models on your Virelo server through the
APIs they already speak: OpenAI's (Chat Completions, Responses, Completions, embeddings) and Anthropic's
(Messages). It runs as its own service (`gateway`) behind Traefik:

| Base URL | Protocol |
| --- | --- |
| `https://<your-server>/v1` | OpenAI-compatible |
| `https://<your-server>/anthropic` | Anthropic-compatible (clients append `/v1/messages`) |

Every request needs a Virelo API key. Prompts and outputs pass through and are never stored.

## Endpoints

| Method and path | What it does |
| --- | --- |
| `GET /v1/models`, `GET /v1/models/{id}` | The model aliases this key may use, with what serves them (`?all=true` also lists unavailable ones) |
| `POST /v1/chat/completions` | OpenAI Chat Completions: streaming, tools (function calling), `reasoning_effort` |
| `POST /v1/responses`, `GET /v1/responses/{id}`, `POST /v1/responses/{id}/cancel` | OpenAI Responses API (used by Codex); a stored response can be fetched only by the user who created it |
| `POST /v1/completions` | OpenAI (legacy) Completions |
| `POST /v1/embeddings` | Embeddings (BGE-M3, 1024 dimensions) |
| `POST /v1/rerank` | Reranking in the common Cohere/Jina format: `{model, query, documents, top_n, return_documents}` → `{results: [{index, relevance_score}]}` |
| `POST /v1/ide/completions` | Inline autocomplete (fill-in-the-middle), see below |
| `GET /anthropic/v1/models` | Chat aliases in Anthropic's list format |
| `POST /anthropic/v1/messages` | Anthropic Messages: streaming, tool use, thinking |
| `POST /anthropic/v1/messages/count_tokens` | Token count for a Messages request |

The protocols themselves are implemented by the model servers: vLLM on GPU installations, llama.cpp on CPU
installations. Both serve all of the chat endpoints above natively; text-embeddings-inference serves embeddings
and reranking. The gateway adds authentication, per-key permissions and limits, stable model names, priority
admission, cancellation and metering. It does not translate one protocol into another, so a feature behaves
as the model server implements it. The one exception is a few Responses API tool types the model servers do not
accept (below).

### Responses API differences

- **Namespaced tools** (`{"type": "namespace", "tools": [...]}`, which Codex sends for groups of tools) are
  passed to the model as ordinary functions. When the model calls one, the reply carries the call's `namespace`
  again, so the client can route it. A name that clashes with another tool's is sent as
  `<namespace>__<name>`.
- **Freeform tools** (`{"type": "custom", ...}`, such as Codex's `apply_patch`, whose argument is raw text that
  may have to match a grammar) are passed to the model as functions with one string argument, `input`, and the
  grammar in the description. The model's call comes back as a `custom_tool_call` with that text as `input`;
  earlier calls and their outputs in the request are converted the same way.
- **Tools that OpenAI runs on its own servers** (web search, file search, code interpreter, image generation,
  computer use, remote MCP) cannot run here. They are left out of the request instead of failing it, and a
  `tool_choice` that names one becomes `auto`. Client-side tools (functions) are unaffected.

## Model aliases

Clients ask for an alias, never a file path or a model's own name, so an administrator can change the model
behind an alias without anyone changing their configuration:

| Alias | Serves | Default |
| --- | --- | --- |
| `virelo-general` | the chat model | |
| `virelo-coder` | the chat model | `reasoning_effort: medium` |
| `virelo-coder-fast` | the chat model | `reasoning_effort: low` |
| `virelo-reasoner` | the chat model | `reasoning_effort: high` |
| `virelo-embedding` | BGE-M3 | |
| `virelo-reranker` | BGE reranker v2 m3 | |
| `virelo-autocomplete` | the autocomplete model, when one is installed | |

A default applies only when the request does not set the value itself. Responses show the alias as `model`.
`GET /v1/models` reports each alias's context length, which protocols it accepts, whether its model server is
answering, and its licence (`virelo.model`).

Administrators manage aliases in the admin console under **Model gateway** (add, repoint, disable, delete; every
change is in the audit log). The gateway picks changes up within ten seconds.

## API keys

Create keys in **Settings → API keys**. Send a key as `Authorization: Bearer vk_…` or `x-api-key: vk_…`.

- **Models only** (an *inference* key) works only on the gateway. Anyone holding it can use the models on your
  account's allowance, but cannot read your files, chats or settings. Use this kind for IDEs and agents.
- **Full API** acts as you everywhere in the Virelo API, the gateway included. Use it for your own scripts.

A key can also have:

- an expiry date;
- a list of models (aliases) and endpoints it may use (empty means all);
- a limit on requests per minute and on tokens per day.

Revoking a key takes effect within five seconds. A key whose owner is suspended or deleted stops working too.
See [API_KEY_SECURITY.md](API_KEY_SECURITY.md).

## Limits and priorities

Gateway tokens count toward the user's daily token allowance (the same allowance as chat in the web app, set
under **Quotas** in the admin console), together with the key's own `tokens per day` limit.

The gateway admits requests to each model server by priority, highest first:

| Priority | Work |
| --- | --- |
| P0 | inline autocomplete |
| P1 | interactive requests (chat, coding agents, embeddings) |
| P2, P3 | work a client marks as less urgent with `x-virelo-priority: 2` or `3` (a client can lower its priority, never raise it) |

Each model server has a fixed number of concurrent slots, and one user can hold at most a few of them
(`VIRELO_GATEWAY_SLOTS_*`, `VIRELO_GATEWAY_SLOTS_PER_USER`). When the slots are full, a request waits, at most
2 s for autocomplete and 60 s for interactive work. It then gets `503` with `Retry-After` rather than an
unbounded queue. Image and video generation run on their own GPU and queues and never compete for these slots.

Closing the connection cancels the request: streamed and non-streamed generations stop on the model server too.
An editor relies on this when the user keeps typing.

## Errors

Errors come in the shape of the protocol that was called, so SDKs show them properly:

- OpenAI: `{"error": {"message", "type", "param", "code"}}`;
- Anthropic: `{"type": "error", "error": {"type", "message"}}`.

| Status | When |
| --- | --- |
| 401 | missing, invalid, revoked or expired key |
| 403 | the key may not use this endpoint |
| 404 | unknown model, or one the key may not use |
| 413 | body over `VIRELO_GATEWAY_MAX_BODY_MB` (32 MB) |
| 429 | too many wrong keys from one address, requests-per-minute, key tokens-per-day or account daily allowance reached (`Retry-After` is set) |
| 503 | the model server is busy (`Retry-After`) or not running |

Every response carries `x-request-id`; send your own to correlate logs.

## Autocomplete: `POST /v1/ide/completions`

```json
{"prefix": "def fib(n):\n    ", "suffix": "\n\nprint(fib(10))\n", "path": "fib.py",
 "context": [{"path": "utils.py", "text": "..."}], "max_tokens": 64, "max_lines": 1}
```

The response is `{"id", "object": "ide.completion", "model", "completion", "finish_reason", "usage"}`, where
`completion` is the text to insert at the cursor. `model` defaults to `virelo-autocomplete`. The gateway builds
the fill-in-the-middle prompt in the format of the model family set on the alias (`defaults.fim`:
`qwen2.5-coder`, `starcoder2`, `mellum`, `granite-code` or `deepseek-coder`). For every family except
DeepSeek-Coder it includes up to eight context files. It also drops a tail
that repeats the text after the cursor. This endpoint answers `503 model_unavailable` until an autocomplete model
is installed (see [models.md](models.md)).

## Request log and metrics

Each request is recorded in `gateway_requests`. A record holds who sent it (user and key) and what it used
(protocol, alias, the model behind it, priority, whether it streamed). It also holds the outcome: status, error,
queue time, time to first token, duration, token counts, the number of tool calls, the client's `User-Agent` and
the session id it sent. It holds **no prompts or outputs**. Users can read their own records; administrators can
read everyone's. The nightly maintenance deletes records older than `VIRELO_GATEWAY_LOG_DAYS` (default 30, at
least 2).

The admin console's **Model gateway** page shows the last 24 hours per alias and protocol: requests, users,
tokens, time to first token (p50, p95) and errors. Prometheus scrapes `gateway:8100/metrics`
(`virelo_gateway_requests_total`, `_ttft_seconds`, `_duration_seconds`, `_queue_seconds`, `_tokens_total`,
`_active`, `_waiting`). That path is not routed by Traefik, so it is not public.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `VIRELO_GATEWAY_SLOTS_LLM` | 24 | concurrent requests to the chat model server |
| `VIRELO_GATEWAY_SLOTS_CODER` | 16 | to the autocomplete model server |
| `VIRELO_GATEWAY_SLOTS_EMBED`, `_RERANK` | 8 | to embeddings and reranking |
| `VIRELO_GATEWAY_SLOTS_PER_USER` | 6 | slots one user may hold per model server |
| `VIRELO_GATEWAY_MAX_BODY_MB` | 32 | largest request body |
| `VIRELO_GATEWAY_BAD_KEY_LIMIT` | 30 | wrong API keys one address may send per minute before it gets `429` |
| `VIRELO_GATEWAY_LOG_DAYS` | 30 | request log retention |
| `VIRELO_CODER_BASE_URL` | `http://coder:8000/v1` | the autocomplete model server |

## Connecting clients

Most clients only need a base URL, a key and a model alias:

```sh
# OpenAI-compatible clients and SDKs
export OPENAI_BASE_URL=https://<your-server>/v1
export OPENAI_API_KEY=vk_...            # a "Models only" key
# model: virelo-coder

# Anthropic-compatible clients and SDKs
export ANTHROPIC_BASE_URL=https://<your-server>/anthropic
export ANTHROPIC_API_KEY=vk_...
```

```python
from openai import OpenAI

client = OpenAI(base_url="https://<your-server>/v1", api_key="vk_...")
print(client.chat.completions.create(model="virelo-coder", messages=[{"role": "user", "content": "Hi"}]))
```

Editors that speak the Agent Client Protocol (Zed, JetBrains IDEs, Neovim, Emacs) can run Virelo's own coding
agent, `virelo acp`, which uses the gateway: see [ACP_INTEGRATION.md](ACP_INTEGRATION.md).

Settings for Claude Code, Codex, OpenCode, Kilo Code, Cline, Continue, Qwen Code, Aider and OpenHands are in
[CODING_TOOLS.md](CODING_TOOLS.md). Which tools have been tested against the gateway, with what results, is
recorded in [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md); a tool is listed there only after it has been
run against a real server.

## Troubleshooting

- **401 for a key that just worked:** the key was revoked or expired, or its owner was suspended.
- **404 `model_not_found`:** check `GET /v1/models` with the same key. The alias may be disabled, or the key may
  be limited to other models.
- **503 `model_unavailable`:** the model server behind the alias is starting or stopped. Check
  `./infrastructure/install/stack.sh ps llm` and the alias's status in the admin console.
- **503 `busy`:** all slots are taken; retry after `Retry-After`. If this happens often, look at the
  *waiting* and *active* gauges in Grafana before raising the slot counts.
- **A full API key works on `/api` but an inference key doesn't:** that is intended.
