# Codex CLI setup

Codex CLI talks to Virelo through the OpenAI Responses API
([OPENAI_RESPONSES_COMPATIBILITY.md](OPENAI_RESPONSES_COMPATIBILITY.md)). The full configuration and its reasons
are in [CODING_TOOLS.md](CODING_TOOLS.md#codex-cli).

## What works

Codex CLI 0.174.0 passed 3 of 3 runs of the test task (fix two bugs so the tests pass) against gpt-oss-20b behind
`virelo-coder` ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)): reading files,
editing with `apply_patch` and running commands. Codex's namespaced and freeform tools are converted by the
gateway so the model can call them.

## Connect

You need a **Models only** key (Settings → API keys) and the `virelo` command line ([VIRELO_CLI.md](VIRELO_CLI.md)).

```sh
virelo connect https://<your-server>      # once: asks for the key, keeps it in the keychain
virelo connect codex                      # writes the virelo profile
codex --profile virelo
```

`virelo connect codex --print` shows what it would write. `--model virelo-reasoner` picks another alias.
`virelo disconnect codex` undoes it and keeps backups.

## Manual configuration

`~/.codex/virelo.config.toml` (Codex 0.174 and later keep each profile in its own file):

```toml
model = "virelo-coder"
model_provider = "virelo"
model_catalog_json = "/home/you/.codex/virelo-models.json"

[model_providers.virelo]
name = "Virelo"
base_url = "https://<your-server>/v1"
wire_api = "responses"

[model_providers.virelo.auth]
command = "virelo"
args = ["connect", "--print-key"]
```

`virelo-models.json` is a one-model catalog that `virelo connect codex` writes with the context window the server
reports. Without it, Codex treats `virelo-coder` as unknown and leaves out `apply_patch` while still telling the
model to use it; in testing that dropped the pass rate to 1 of 3. Writing it by hand is not documented here, so
use `virelo connect codex` for it. Instead of `auth`, `env_key = "SOME_VARIABLE"` in the provider table reads the
key from an environment variable.

## Verify

```sh
virelo test                     # server, key and model answer
codex exec --profile virelo "Say hello"
```

The request should appear under your account in the gateway's request log with Codex's client name.

## Known limits

- Codex's web search and other tools OpenAI runs on its servers are not available; the gateway leaves them out.
- How well it works depends on the model behind the alias. The results above are for gpt-oss-20b on a small task.
