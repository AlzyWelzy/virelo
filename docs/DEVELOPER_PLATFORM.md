# Developer platform

Virelo serves its models to the tools developers already use: coding agents, editors, SDKs and scripts, with a
Virelo API key and nothing hosted elsewhere. This page shows the pieces and where each is documented. What
has been tested, and how, is in [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md).

| You want to | Use | Read |
| --- | --- | --- |
| Call the models from any OpenAI- or Anthropic-compatible client or SDK | The model gateway: `/v1` and `/anthropic` | [MODEL_GATEWAY.md](MODEL_GATEWAY.md) |
| Give a person or a tool a key that can only use models | A **Models only** key, with model, endpoint, rate and token limits | [API_KEY_SECURITY.md](API_KEY_SECURITY.md) |
| Use Claude Code, Codex, OpenCode, Kilo Code, Continue, Cline, Qwen Code, Aider, OpenHands or Roo Code | `virelo connect TOOL` (Roo Code: its settings) | [CODING_TOOLS.md](CODING_TOOLS.md) |
| Run an agent inside Zed, a JetBrains IDE, Neovim or Emacs | `virelo acp` (Agent Client Protocol) | [ACP_INTEGRATION.md](ACP_INTEGRATION.md) |
| Get inline completion in VS Code | The Virelo extension (`.vsix` on each release) | [VS_CODE_EXTENSION.md](VS_CODE_EXTENSION.md) |
| Serve a fast completion model next to the chat model | `sudo ./install.sh --autocomplete` (two GPUs) | [FIM_AUTOCOMPLETE.md](FIM_AUTOCOMPLETE.md) |
| Let agents and scripts find their way around a project's code (map, symbols, references, search by meaning) | The code index of a coding project | [CODEBASE_INTELLIGENCE.md](CODEBASE_INTELLIGENCE.md) |
| Hand a task to an agent that works on the server on its own branch, several at once, and pick it up from any device | Coding sessions (IDE, `virelo session`, API) | [CODING_SESSIONS.md](CODING_SESSIONS.md) |
| Run a project's dev server in its sandbox and open it in your browser | Background processes and `virelo preview` | [PREVIEWS.md](PREVIEWS.md) |
| Split a goal between several agents, with each task's changes checked, reviewed and merged, then QA'd | Coding teams (IDE, `virelo team`, API) | [CODING_TEAMS.md](CODING_TEAMS.md) |
| Sign in from a terminal, connect tools, pick the default model, check the connection | `virelo login`, `connect`, `status`, `test` | [VIRELO_CLI.md](VIRELO_CLI.md) |
| Script Virelo itself (chat, files, search, jobs) | The Python SDK and `virelo` command line | [SDK.md](SDK.md) |

## Guides

| Topic | Read |
| --- | --- |
| What each API supports: fields, streaming, tool calls, errors, curl examples | [OPENAI_CHAT_COMPATIBILITY.md](OPENAI_CHAT_COMPATIBILITY.md), [OPENAI_RESPONSES_COMPATIBILITY.md](OPENAI_RESPONSES_COMPATIBILITY.md), [ANTHROPIC_MESSAGES_COMPATIBILITY.md](ANTHROPIC_MESSAGES_COMPATIBILITY.md) |
| Which models stand behind the aliases, and what each supports | [MODEL_COMPATIBILITY.md](MODEL_COMPATIBILITY.md) |
| Setting up one tool | [CLAUDE_CODE_SETUP.md](CLAUDE_CODE_SETUP.md), [CODEX_SETUP.md](CODEX_SETUP.md), [CONTINUE_SETUP.md](CONTINUE_SETUP.md), [CLINE_SETUP.md](CLINE_SETUP.md), [ROO_CODE_SETUP.md](ROO_CODE_SETUP.md), [AIDER_SETUP.md](AIDER_SETUP.md), [ZED_SETUP.md](ZED_SETUP.md), [JETBRAINS_SETUP.md](JETBRAINS_SETUP.md) |
| Inline completion and its model | [VS_CODE_EXTENSION.md](VS_CODE_EXTENSION.md), [FIM_AUTOCOMPLETE.md](FIM_AUTOCOMPLETE.md) |
| Virelo as an MCP server, and MCP in the ACP agent | [MCP_INTEGRATION.md](MCP_INTEGRATION.md) |
| Working on code that lives on the server, and sessions that outlast your connection | [REMOTE_WORKSPACES.md](REMOTE_WORKSPACES.md), [PERSISTENT_SESSIONS.md](PERSISTENT_SESSIONS.md) |

## How the pieces fit

```
 coding agents, editors, SDKs                      Virelo server
 ───────────────────────────                       ─────────────────────────────────────────────
 Claude Code ─── Anthropic Messages ──┐
 Codex ───────── OpenAI Responses ────┤
 OpenCode, Kilo, Cline, Continue,     ├─ HTTPS ─▶ Traefik ─▶ gateway ─▶ vLLM (chat model, GPU 0)
 Qwen Code, Aider, OpenHands, Roo ─── │  + key             (keys, limits,  ├▶ vLLM (autocomplete model)
   OpenAI Chat Completions ───────────┤                    priorities,     ├▶ embeddings, reranker
 VS Code extension ── /v1/ide/completions                  request log)    
 Zed, JetBrains, Neovim, Emacs                                             
   └─ ACP over stdio ─▶ virelo acp (on your computer) ─▶ OpenAI Chat Completions
```

- One set of **model aliases** (`virelo-coder`, `virelo-coder-fast`, `virelo-reasoner`, `virelo-autocomplete`,
  …) works across every protocol, so an administrator can change the model behind an alias without anyone
  changing a configuration.
- The gateway admits requests **by priority**: autocomplete first, then everything else; a client can lower
  its own requests' priority (`X-Virelo-Priority`) for batch work. When every slot is busy it answers 503 with
  `Retry-After` instead of queueing without limit.
- Every request is **logged** with its alias, client name, tokens, timings and tool calls, never its prompt or
  output. Administrators see usage per alias in the admin console (Model gateway) and request rates,
  latency, tokens and slot use on the **Virelo model gateway** dashboard in Grafana.
- Keys are kept in the **system keychain** on developers' computers (`virelo connect`); tools that can run a
  command for their key ask `virelo connect --print-key`.

## What is not there

- Coding teams split a goal between agents and merge their work into a team branch. Running one task with
  several agents and keeping the best, and a button that merges into your own branch, are not built yet: see
  [CODING_TEAMS.md](CODING_TEAMS.md#not-covered-yet).
- Previews open on the developer's own computer (`virelo preview`), not at a URL on Virelo: see
  [PREVIEWS.md](PREVIEWS.md#what-works-and-what-doesnt).
- Cursor and Windsurf (now Devin Desktop) are not supported: see
  [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#cursor-and-windsurf).
- The ACP agent has been tested with the official ACP client library, not yet inside each editor's own
  interface.
