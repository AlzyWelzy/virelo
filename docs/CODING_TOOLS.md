# Coding tools

How to point third-party coding agents at your Virelo server. Every configuration on this page is the one
`infrastructure/tests/clients/clients.sh` runs against a real server; what passed, and how often, is in
[CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md).

You need a **Models only** API key (Settings → API keys) and Virelo's command line (`pip install virelo`, from
`sdk/python`, see [SDK.md](SDK.md)). Connect once; the key goes into the system keychain:

```sh
virelo connect https://virelo.example.org
```

Then let `virelo connect TOOL` (or `virelo setup TOOL`, the same) write each tool's configuration:

```sh
virelo connect codex          # or claude, opencode, kilo, continue, cline, qwen-code, aider, openhands, vscode, roo
virelo connect codex --print  # show what it would write, change nothing
virelo disconnect codex       # undo it; backups are kept
```

It backs up a file before changing it (`<name>.virelo-backup-<time>`), changes only Virelo's part of it, and
never writes the key into another tool's files: tools that can run a command for their key run
`virelo connect --print-key`, and for tools that read it from an environment variable it prints the line that
fills the variable from the keychain. For those, start the tool from a shell where you ran
`eval "$(virelo setup TOOL --env)"`.

`virelo-coder` is the model for agents (`--model` picks another alias, `virelo model use ALIAS` changes the
default, and `virelo models` lists them; see
[MODEL_GATEWAY.md](MODEL_GATEWAY.md#model-aliases)). Below, `https://virelo.example.org` stands for your
server and `vk_...` for a key, for those who prefer to write the configuration by hand.

## Claude Code

```sh
virelo setup claude-code
claude --settings ~/.claude/virelo-settings.json
```

Claude Code speaks Anthropic's Messages API, which the gateway serves under `/anthropic`. The generated file
leaves your own `~/.claude/settings.json` alone; Virelo is used only when you pass `--settings` (an alias such
as `alias vclaude='claude --settings ~/.claude/virelo-settings.json'` helps):

```json
{
  "apiKeyHelper": "virelo connect --print-key",
  "env": {
    "ANTHROPIC_BASE_URL": "https://virelo.example.org/anthropic",
    "ANTHROPIC_MODEL": "virelo-coder",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "virelo-coder-fast",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  }
}
```

Without the helper, the environment works too: `ANTHROPIC_BASE_URL` as above and the key in
`ANTHROPIC_AUTH_TOKEN` (sent as `Authorization: Bearer`) or `ANTHROPIC_API_KEY` (sent as `x-api-key`); the
gateway accepts both. `ANTHROPIC_MODEL` picks the alias (`virelo setup claude-code --model virelo-reasoner`
writes another one); `ANTHROPIC_DEFAULT_HAIKU_MODEL` is for Claude Code's small background requests.

The model behind the aliases is an open-weight model (gpt-oss-20b on the reference server), not a Claude model,
and nothing in Virelo claims otherwise. How well Claude Code works depends on that model: in the tests it read,
edited and ran tests over several steps, but its prompts are written for Claude models. Web search, which
Anthropic runs on its own servers, is not available. Claude Code itself is not free software; it is listed
because many people already use it.

## Codex CLI

```sh
virelo setup codex
codex --profile virelo
```

Codex uses the Responses API. The setup writes a profile, `~/.codex/virelo.config.toml`, which Codex layers
over your `~/.codex/config.toml` only when you pass `--profile virelo` (Codex 0.174 and later keep each profile
in its own file); your own configuration is not changed:

```toml
model = "virelo-coder"
model_provider = "virelo"
model_catalog_json = "/home/you/.codex/virelo-models.json"

[model_providers.virelo]
name = "Virelo"
base_url = "https://virelo.example.org/v1"
wire_api = "responses"

[model_providers.virelo.auth]
command = "virelo"
args = ["connect", "--print-key"]
```

(`auth` runs the command for the key; `env_key = "SOME_VARIABLE"` in the provider table is the alternative.)
`virelo-models.json` is a one-model catalog for Codex: without it Codex treats `virelo-coder` as an unknown
model, leaves out its file-editing tool (`apply_patch`) while still telling the model to use it, and assumes a
much larger context window. The entry carries the context window the server reports for the alias and short
instructions of Virelo's own (Codex requires some). With it, Codex passed 3 of 3 test runs instead of 1 of 3.
Codex's web search is a tool that
OpenAI runs on its own servers, so it is not available here: the gateway leaves it out of the request (see
[MODEL_GATEWAY.md](MODEL_GATEWAY.md#responses-api-differences)).

## OpenCode

```sh
virelo setup opencode
eval "$(virelo setup opencode --env)"
opencode -m virelo/virelo-coder
```

The setup adds a `virelo` provider to `~/.config/opencode/opencode.json` (a file with comments is left alone;
then add this by hand):

```json
{
  "provider": {
    "virelo": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Virelo",
      "options": { "baseURL": "https://virelo.example.org/v1", "apiKey": "{env:VIRELO_API_KEY}" },
      "models": {
        "virelo-coder": { "name": "virelo-coder", "tool_call": true },
        "virelo-coder-fast": { "name": "virelo-coder-fast", "tool_call": true }
      }
    }
  }
}
```

## Kilo Code (command line)

```sh
virelo setup kilo
eval "$(virelo setup kilo --env)"
kilo -m virelo/virelo-coder
```

Kilo's command line reads the same format from `~/.config/kilo/kilo.json`.

## Cline (command line)

```sh
virelo setup cline      # prints the command below
cline auth -p openai -b https://virelo.example.org/v1 -m virelo-coder -k "$(virelo connect --print-key)"
cline
```

`-p openai` is Cline's OpenAI-compatible provider; Cline then keeps the key in its own settings (`~/.cline`). In
the VS Code extension, choose the provider **OpenAI Compatible** and enter the same base URL, key and model ID.

## Continue (command line and editors)

```sh
virelo setup continue
eval "$(virelo setup continue --env)"
cn
```

The setup creates `~/.continue/config.yaml` when there is none. It does not edit an existing one; it prints the
model entry to add to its `models:` list instead. Continue fills `${{ secrets.VIRELO_API_KEY }}` from the
environment variable of that name (or from `~/.continue/.env`):

```yaml
models:
  - name: Virelo (virelo-coder)
    provider: openai
    model: virelo-coder
    apiBase: https://virelo.example.org/v1
    apiKey: ${{ secrets.VIRELO_API_KEY }}
    roles: [chat, edit, apply]
    capabilities: [tool_use]
```

The editor extensions read the same file. Do not share `cn --verbose` logs (`~/.continue/logs/cn.log`):
Continue 1.5.47 writes the API key into them.

## Qwen Code

```sh
virelo setup qwen-code
eval "$(virelo setup qwen-code --env)"
qwen
```

The setup selects the OpenAI-compatible sign-in in `~/.qwen/settings.json`
(`{"security": {"auth": {"selectedType": "openai"}}}`); the environment provides `OPENAI_BASE_URL`,
`OPENAI_MODEL` and `OPENAI_API_KEY`.

## Aider

```sh
eval "$(virelo setup aider --env)"      # OPENAI_API_BASE and OPENAI_API_KEY
aider --model openai/virelo-coder --no-show-model-warnings
```

Aider edits the files you add to the chat and commits each change with a message it writes. With
`--auto-test --test-cmd "..."` it runs your tests after each change and keeps fixing while they fail.

## OpenHands (command line)

```sh
eval "$(virelo setup openhands --env)"  # LLM_MODEL, LLM_BASE_URL, LLM_API_KEY
openhands --override-with-envs
```

OpenHands 1.16.0 from PyPI needs `authlib` installed next to it (`pip install openhands==1.16.0 authlib`); it
imports it without declaring it.

## Roo Code (VS Code)

Roo Code is a VS Code extension with no command line, and it keeps its settings in VS Code's extension
storage, so `virelo connect roo` only prints these values. Set its API provider in Roo Code's settings:

| Setting | Value |
| --- | --- |
| API Provider | OpenAI Compatible |
| Base URL | `https://virelo.example.org/v1` |
| API Key | `vk_...` (or the output of `virelo connect --print-key`) |
| Model | `virelo-coder` |

(The tests pass the same values through Roo Code's extension API: `apiProvider: "openai"`, `openAiBaseUrl`,
`openAiApiKey`, `openAiModelId`.) Roo Code's repository was archived after 3.54.0 (May 2026), so it
gets no more fixes, and 3.54.0 does not work in recent VS Code releases: in VS Code 1.149 it stops with "Could
not find ripgrep binary", because VS Code moved the ripgrep binary it ships. The tests used VS Code 1.120.0,
where it works.

## Editors with the Agent Client Protocol

Zed, JetBrains IDEs, Neovim and Emacs can run Virelo's own agent instead: see [ACP_INTEGRATION.md](ACP_INTEGRATION.md). For inline
completion in VS Code, see [VS_CODE_EXTENSION.md](VS_CODE_EXTENSION.md).

## Tools not covered here

- **Cursor** and **Windsurf** are closed-source editors whose own agent and completion features run through
  their vendors' servers; see [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#cursor-and-windsurf).

Any other tool that lets you set an OpenAI- or Anthropic-compatible base URL should work the same way, but is
not listed as working until it has been run against a real server.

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
