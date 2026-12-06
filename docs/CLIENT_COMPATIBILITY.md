# Client compatibility

What has been verified against the [model gateway](MODEL_GATEWAY.md) on a real Virelo server, and how. A client
or feature is listed as working only after it has been run against a real server; nothing here is inferred from
documentation.

## Protocol conformance

Verified by `backend/tests/e2e/test_gateway.py` against the GPU installation (vLLM 0.34, gpt-oss-20b, BGE-M3,
BGE reranker v2 m3) through the public Traefik route. Last run: 2026-12-06, 5 tests passed.

| Endpoint | Verified |
| --- | --- |
| `GET /v1/models`, `/v1/models/{id}`, `/anthropic/v1/models` | listing filtered by the key's allowed models; context length, protocols, availability |
| `POST /v1/chat/completions` | plain; streamed (usage chunk hidden unless `stream_options.include_usage`); tool calls with `tool_choice: required`; alias defaults (`reasoning_effort`) |
| `POST /v1/completions` | plain |
| `POST /v1/responses` | plain; streamed with a function call (`response.created` … `response.completed`); retrieval refused to other users |
| `POST /anthropic/v1/messages` | plain; streamed (`message_start` … `message_stop`); tool use with `tool_choice: any` |
| `POST /anthropic/v1/messages/count_tokens` | token count |
| `POST /v1/embeddings` | batch of two, 1024 dimensions |
| `POST /v1/rerank` | ranking, `top_n`, `return_documents` |
| Errors | 401/403/404/400/429 in each protocol's own error shape; `Retry-After` on 429 |
| Keys | inference keys refused by `/api`; model, endpoint and tokens-per-day limits; expiry and revocation within 5 s |
| Request log | one record per request with tokens, time to first token, tool calls and client name |

`POST /v1/ide/completions` (autocomplete) is tested by the same suite once an autocomplete model is installed.

On CPU installations (llama.cpp server b12973), `/v1/chat/completions`, `/v1/completions`, `/v1/responses`,
`/v1/messages` and `/v1/messages/count_tokens` were checked to answer directly on the model server.

## Virelo's own agent for ACP editors

`virelo acp` ([ACP.md](ACP.md)), from the Python command line:

| Check | Result |
| --- | --- |
| Protocol | The official ACP client library (agent-client-protocol 1.1) validates every message: initialize, session/new with modes, session/prompt, session/set_mode, session/cancel, session/update kinds (message and thought chunks, tool_call, tool_call_update with diff and terminal content), session/request_permission, fs/read_text_file, fs/write_text_file and the terminal methods. 9 tests in `sdk/python/tests/test_acp.py`. |
| Live model | `sdk/python/tests/test_acp_live.py` against the reference server (gpt-oss-20b behind `virelo-coder`, through the public route): the agent fixed a bug in a small project, ran its test after asking permission, and reported the result. 2026-12-06, passed. |
| Inside Zed, JetBrains, Neovim, Emacs | Not yet tested in the editors' own user interfaces. |
## Virelo's VS Code extension

[VSCODE.md](VSCODE.md). Tested in VS Code stable (downloaded by `@vscode/test-electron`, headless, 2026-12-06)
against the reference server's `virelo-autocomplete` (Qwen2.5-Coder-1.5B, FP8): suggestions shown and accepted
with the inline-suggestion commit command (what Tab runs), including a name only defined in another open file.

## Coding tools and IDE clients

Not yet tested. Each tool will be added here with its version, the configuration used, and what worked and what
did not, after it has been run in a throwaway container against a real server.
