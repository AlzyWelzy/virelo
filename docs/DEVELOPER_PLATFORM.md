# Developer platform

Virelo serves its models to the tools developers already use: coding agents, editors, SDKs and scripts, with a
Virelo API key and nothing hosted elsewhere. This page shows the pieces and where each is documented. What
has been tested, and how, is in [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md).

| You want to | Use | Read |
| --- | --- | --- |
| Call the models from any OpenAI- or Anthropic-compatible client or SDK | The model gateway: `/v1` and `/anthropic` | [MODEL_GATEWAY.md](MODEL_GATEWAY.md) |
| Give a person or a tool a key that can only use models | A **Models only** key, with model, endpoint, rate and token limits | [API_KEY_SECURITY.md](API_KEY_SECURITY.md) |
| Use Claude Code, Codex, OpenCode, Kilo Code, Continue, Cline, Qwen Code, Aider, OpenHands or Roo Code | `virelo setup TOOL` (Roo Code: its settings) | [CODING_TOOLS.md](CODING_TOOLS.md) |
| Run an agent inside Zed, a JetBrains IDE, Neovim or Emacs | `virelo acp` (Agent Client Protocol) | [ACP.md](ACP.md) |
| Get inline completion in VS Code | The Virelo extension (`.vsix` on each release) | [VSCODE.md](VSCODE.md) |
| Serve a fast completion model next to the chat model | `sudo ./install.sh --autocomplete` (two GPUs) | [AUTOCOMPLETE.md](AUTOCOMPLETE.md) |
| Let agents and scripts find their way around a project's code (map, symbols, references, search by meaning) | The code index of a coding project | [CODEBASE_INTELLIGENCE.md](CODEBASE_INTELLIGENCE.md) |
| Script Virelo itself (chat, files, search, jobs) | The Python SDK and `virelo` command line | [SDK.md](SDK.md) |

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

- Virelo's own agent runs on the developer's computer (`virelo acp`); remote workspaces on the server, parallel
  agents and persistent coding sessions are not built yet.
- Cursor and Windsurf (now Devin Desktop) are not supported: see
  [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#cursor-and-windsurf).
- The ACP agent has been tested with the official ACP client library, not yet inside each editor's own
  interface.
