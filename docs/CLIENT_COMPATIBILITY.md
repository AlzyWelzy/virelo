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

`virelo acp` ([ACP_INTEGRATION.md](ACP_INTEGRATION.md)), from the Python command line:

| Check | Result |
| --- | --- |
| Protocol | The official ACP client library (agent-client-protocol 1.1) validates every message: initialize, session/new with modes, session/prompt, session/set_mode, session/cancel, session/update kinds (message and thought chunks, tool_call, tool_call_update with diff and terminal content), session/request_permission, fs/read_text_file, fs/write_text_file and the terminal methods. 9 tests in `sdk/python/tests/test_acp.py`. |
| Live model | `sdk/python/tests/test_acp_live.py` against the reference server (gpt-oss-20b behind `virelo-coder`, through the public route): the agent fixed a bug in a small project, ran its test after asking permission, and reported the result. 2026-12-06, passed. |
| Inside Zed | Zed 1.32 on Linux (Ubuntu 24.04 in a throwaway VM, virtual display, software Vulkan), against a CPU-only Virelo 0.5.1 with Qwen3.5-4B, 2026-12-12. Both agents from the documented `agent_servers` settings appear under External Agents. Local (`virelo acp`): the agent read a file, asked to edit it with the diff shown in the permission card, the edit landed through Zed (Keep/Reject review bar), a rejected edit left the file alone, and a command ran in Zed's terminal with its output shown. Remote (`virelo acp --remote`): the server's coder agent created and committed a file on the session branch; Zed showed the plan and "changed 1 file on the session's branch", and the local folder stayed untouched. Found and fixed: the permission card showed no diff (the request now carries the proposed change). |
| Inside JetBrains, Neovim, Emacs | Not yet tested in the editors' own user interfaces. |
## Virelo's VS Code extension

[VS_CODE_EXTENSION.md](VS_CODE_EXTENSION.md). Tested in VS Code stable (downloaded by `@vscode/test-electron`, headless, 2026-12-06)
against the reference server's `virelo-autocomplete` (Qwen2.5-Coder-1.5B, FP8): suggestions shown and accepted
with the inline-suggestion commit command (what Tab runs), including a name only defined in another open file.

## Coding tools and IDE clients

Each tool ran in a throwaway container on the reference server (gpt-oss-20b behind `virelo-coder`), through
the public route, with the configuration `virelo setup` writes ([CODING_TOOLS.md](CODING_TOOLS.md)); Roo Code
ran inside VS Code with the settings in its section there. The task, the same for every tool: fix the two bugs
in a small Python file so that its tests pass, without changing the tests. A run passes when, after the tool
exits, the tests pass and the test file is unchanged. Command: `VIRELO_CLIENTS_RUNS=3
infrastructure/tests/clients/clients.sh` ([CODING_TOOLS.md](CODING_TOOLS.md#testing-them-yourself)), 2026-12-06.

| Tool | Version | Protocol | Passed | Gateway log over all runs (requests, tool calls, tokens in + out) |
| --- | --- | --- | --- | --- |
| Claude Code | 2.1.337 | Anthropic Messages | 3 of 3 | 28 requests, 24 tool calls, 308,682 + 3,179 |
| Codex CLI | 0.174.0 | OpenAI Responses | 3 of 3 | 25 requests, 22 tool calls, 118,067 + 2,007 |
| OpenCode | 1.19.6 | OpenAI Chat Completions | 2 of 3 | 21 requests, 15 tool calls, 122,456 + 1,305 |
| Kilo Code CLI | 7.8.40 | OpenAI Chat Completions | 3 of 3 | 20 requests, 17 tool calls, 270,627 + 1,006 |
| Continue CLI | 1.5.47 | OpenAI Chat Completions | 3 of 3 | 21 requests, 18 tool calls, 41,305 + 1,876 |
| Cline CLI | 3.0.76 | OpenAI Chat Completions | 3 of 3 | 31 requests, 27 tool calls, 107,780 + 2,510 |
| Qwen Code | 0.29.4 | OpenAI Chat Completions | 3 of 3 | 35 requests, 29 tool calls, 392,551 + 3,186 |
| Aider | 0.86.2 | OpenAI Chat Completions | 3 of 3 | 6 requests, 0 tool calls (Aider edits by text blocks), 5,688 + 19,224 |
| OpenHands CLI | 1.16.0 | OpenAI Chat Completions | 3 of 3 | 34 requests, 27 tool calls, 496,058 + 5,710 |
| Roo Code (VS Code 1.120.0) | 3.54.0 | OpenAI Chat Completions | 2 of 2 | 24 requests, 22 tool calls, 225,219 + 3,316 |

Every request was answered with status 200 and recorded with the tool's own client name. Notes:

- **Codex**: the first full run passed 1 of 3. The model called `apply_patch`, which Codex had not offered,
  because Codex has no metadata for an unknown model and leaves the tool out while its instructions still
  mention it. Since then, `virelo setup codex` gives Codex a one-model catalog entry (so it offers
  `apply_patch` and knows the context window), and the gateway sends Codex's freeform tools to the model as
  functions ([MODEL_GATEWAY.md](MODEL_GATEWAY.md#responses-api-differences)). The row above is the run after
  that change.
- **OpenCode**: in the failed run the model read the test file and ended its turn without changing anything.
  That is the model, not the configuration; the other two runs passed.
- **Aider** and **Qwen Code** commit their change themselves (Aider every time, Qwen Code in one run).
- **Continue**: with `--verbose`, Continue 1.5.47 writes the API key into its log file
  (`~/.continue/logs/cn.log`), so the test harness does not use that flag.
- **Roo Code**: tested through its extension API in VS Code 1.120.0, headless. In the first full run Roo Code
  finished the task in each run, but the harness waited for an event that Roo Code does not send without a
  person at the window; the row above is the run after the harness was fixed. Roo Code 3.54.0 is the last
  release (the project is archived) and does not start tasks in VS Code 1.149 ("Could not find ripgrep binary").

Results depend on the model as much as on the tool: these are for gpt-oss-20b on a small task, not a measure of
the tools in general.

## Cursor and Windsurf

Not supported, and not tested:

- **Cursor** is closed source. Its documentation for custom OpenAI-compatible endpoints could not be checked
  (the pages redirected elsewhere when this was written), so nothing is claimed about it.
- **Windsurf** is now Devin Desktop. Its documentation describes custom model endpoints only for air-gapped
  federal deployments, not for individual users.

Both editors' own agent and completion features run through their vendors' servers.
