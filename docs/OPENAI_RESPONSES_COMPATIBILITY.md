# OpenAI Responses API compatibility

The [model gateway](MODEL_GATEWAY.md) serves OpenAI's Responses API at `https://<your-server>/v1/responses`.
Codex uses it. Keys, aliases and limits are described in [MODEL_GATEWAY.md](MODEL_GATEWAY.md).

## Endpoints

| Method and path | Notes |
| --- | --- |
| `POST /v1/responses` | Create a response, streamed or not. Chat aliases only. |
| `GET /v1/responses/{id}` | Fetch a stored response. Only the user whose key created it can fetch it; others get `404`. The gateway remembers who owns a response for 7 days. |
| `POST /v1/responses/{id}/cancel` | Cancel a response. Same ownership rule. |

## How it works

As with Chat Completions, the model server (vLLM, or llama.cpp on CPU) implements the protocol. The gateway
checks the key, swaps the alias in `model` for the served model's name, and fills `reasoning.effort` from the
alias's default when the request has none (it keeps other `reasoning` fields, such as Codex's `summary`).

Unlike the other endpoints, the gateway rewrites some tools, because the model servers accept only function
tools:

| Tool type | What the gateway does |
| --- | --- |
| `function` | Passed through. |
| `namespace` (groups of tools, sent by Codex) | Flattened into ordinary functions. A call to one comes back with its `namespace`. A name that clashes with another tool is sent as `<namespace>__<name>`. |
| `custom` (freeform tools, such as Codex's `apply_patch`) | Sent as a function with one string argument, `input`, with the grammar in its description. The model's call comes back as a `custom_tool_call` with the text as `input`. Earlier calls and outputs in `input` are converted the same way. |
| Tools that OpenAI runs on its servers: `web_search` (and its preview names), `file_search`, `code_interpreter`, `image_generation`, `computer_use`, `computer_use_preview`, `mcp` | Left out of the request, because nothing here can run them. A `tool_choice` that names one becomes `auto`. |

The code is `backend/src/virelo/gateway/responses_compat.py`; the unit tests are in
`backend/tests/unit/test_gateway.py`.

## What is verified

- `backend/tests/e2e/test_gateway.py` (vLLM, gpt-oss-20b): a plain response; a streamed response with a function
  call (`response.created` through `response.completed`); retrieval refused to another user.
- Codex CLI 0.174.0 passed 3 of 3 runs of the test task with the profile `virelo connect codex` writes
  ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)).
- On CPU installations the llama.cpp server was only checked to answer this endpoint.

## Not supported

- The hosted tools listed above. They are removed silently, not reported as an error, so a client that relies on
  web search gets an answer without it.
- Remote MCP servers as a Responses tool (`type: mcp`). Virelo's own MCP server is for MCP clients, see
  [MCP_INTEGRATION.md](MCP_INTEGRATION.md).
- Anything the model server does not implement fails with the model server's error.

## Errors

OpenAI's shape: `{"error": {"message", "type", "param", "code"}}`, with the statuses in
[MODEL_GATEWAY.md](MODEL_GATEWAY.md#errors).

## Examples

`vk_...` stands for your own **Models only** key.

```sh
curl -s https://<your-server>/v1/responses \
  -H "Authorization: Bearer vk_..." -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "input": "Explain a git rebase in two sentences."}'
```

Streamed, with a function tool:

```sh
curl -sN https://<your-server>/v1/responses \
  -H "Authorization: Bearer vk_..." -H "Content-Type: application/json" \
  -d '{"model": "virelo-coder", "stream": true, "input": "List the files in the project.",
       "tools": [{"type": "function", "name": "list_files",
                  "parameters": {"type": "object", "properties": {}}}]}'
```

The stream starts with `response.created` and ends with `response.completed`. A function call arrives as a
`function_call` output item.

For Codex, see [CODEX_SETUP.md](CODEX_SETUP.md).
