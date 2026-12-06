# Coding tools

How to point third-party coding agents at your Virelo server. Every configuration on this page is the one
`infrastructure/tests/clients/clients.sh` runs against a real server; what passed, and how often, is in
[CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md).

You need:

- the server's address, written below as `https://virelo.example.org`;
- a **Models only** API key (Settings → API keys), written below as `vk_...`;
- a model alias: `virelo-coder` for agents (`GET /v1/models` lists the others, see
  [MODEL_GATEWAY.md](MODEL_GATEWAY.md#model-aliases)).

Keep the key out of shell history and of files you commit: put it in an environment variable from a password
manager or a file only you can read. The examples use `VIRELO_KEY`.

## Claude Code

Claude Code speaks Anthropic's Messages API, which the gateway serves under `/anthropic`.

```sh
export ANTHROPIC_BASE_URL=https://virelo.example.org/anthropic
export ANTHROPIC_API_KEY="$VIRELO_KEY"
export ANTHROPIC_MODEL=virelo-coder
export ANTHROPIC_DEFAULT_HAIKU_MODEL=virelo-coder-fast   # for its small background tasks
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1         # no telemetry or update checks to Anthropic
claude
```

Claude Code is not free software (its licence is Anthropic's commercial terms); it is listed because many
people already use it.

## Codex CLI

Codex uses the Responses API. Add a provider to `~/.codex/config.toml`:

```toml
model = "virelo-coder"
model_provider = "virelo"

[model_providers.virelo]
name = "Virelo"
base_url = "https://virelo.example.org/v1"
env_key = "VIRELO_KEY"
wire_api = "responses"
```

Codex warns that it has no metadata for `virelo-coder`; that is expected. Codex's web search is a tool that
OpenAI runs on its own servers, so it is not available here: the gateway leaves it out of the request (see
[MODEL_GATEWAY.md](MODEL_GATEWAY.md#responses-api-differences)).

## OpenCode

`~/.config/opencode/opencode.json` (or `opencode.json` in a project):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "virelo": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Virelo",
      "options": { "baseURL": "https://virelo.example.org/v1", "apiKey": "{env:VIRELO_KEY}" },
      "models": { "virelo-coder": { "name": "Virelo coder", "tool_call": true } }
    }
  },
  "model": "virelo/virelo-coder"
}
```

## Kilo Code (command line)

Kilo's command line reads the same format from `~/.config/kilo/kilo.json`: use the OpenCode example above
without the `$schema` line.

## Cline (command line)

```sh
cline auth -p openai -b https://virelo.example.org/v1 -m virelo-coder -k "$VIRELO_KEY"
cline "your task"
```

`-p openai` is Cline's OpenAI-compatible provider. In the VS Code extension, choose the provider **OpenAI
Compatible** and enter the same base URL, key and model ID.

## Continue (command line and editors)

`~/.continue/config.yaml`:

```yaml
name: Virelo
version: 1.0.0
schema: v1
models:
  - name: Virelo coder
    provider: openai
    model: virelo-coder
    apiBase: https://virelo.example.org/v1
    apiKey: vk_...
    roles: [chat, edit, apply]
    capabilities: [tool_use]
```

Then `cn` (or `cn -p "your task"`). The editor extensions read the same file. Make the file readable only by
you (`chmod 600`), since it holds the key. Do not share `cn --verbose` logs (`~/.continue/logs/cn.log`):
Continue 1.5.47 writes the API key into them.

## Qwen Code

```sh
export OPENAI_BASE_URL=https://virelo.example.org/v1
export OPENAI_API_KEY="$VIRELO_KEY"
export OPENAI_MODEL=virelo-coder
qwen
```

If it asks how to sign in, choose the OpenAI-compatible option, or put
`{"security": {"auth": {"selectedType": "openai"}}}` in `~/.qwen/settings.json`.

## Aider

```sh
export OPENAI_API_BASE=https://virelo.example.org/v1
export OPENAI_API_KEY="$VIRELO_KEY"
aider --model openai/virelo-coder --no-show-model-warnings
```

Aider edits the files you add to the chat. With `--auto-test --test-cmd "..."` it runs your tests after each
change and keeps fixing while they fail.

## OpenHands (command line)

```sh
export LLM_MODEL=openai/virelo-coder
export LLM_BASE_URL=https://virelo.example.org/v1
export LLM_API_KEY="$VIRELO_KEY"
openhands --override-with-envs
```

OpenHands 1.16.0 from PyPI needs `authlib` installed next to it (`pip install openhands==1.16.0 authlib`); it
imports it without declaring it.

## Editors with the Agent Client Protocol

Zed, JetBrains IDEs, Neovim and Emacs can run Virelo's own agent instead: see [ACP.md](ACP.md). For inline
completion in VS Code, see [VSCODE.md](VSCODE.md).

## Tools not covered here

Roo Code has no command line to test it with, so it has not been tested; its OpenAI-compatible provider takes
the same base URL, key and model as Cline's. Any other tool that lets you set an OpenAI- or Anthropic-compatible
base URL should work the same way, but is not listed as working until it has been run against a real server.

## Testing them yourself

On the server, as a user in the `docker` group:

```sh
infrastructure/tests/clients/clients.sh                  # every tool, once
VIRELO_CLIENTS_RUNS=3 infrastructure/tests/clients/clients.sh aider codex
```

Each tool runs in its own throwaway container on a small task: fix two bugs in a Python file so that its
tests pass, without changing the tests. A throwaway user gets one key per tool; user, keys and request log are
removed at the end. The report shows, per tool, how many runs passed and what the gateway recorded (protocol,
client name, requests, tool calls, tokens, errors). The tool versions are pinned in `clients.sh`.
