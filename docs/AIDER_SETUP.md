# Aider setup

Aider talks to Virelo through OpenAI Chat Completions
([OPENAI_CHAT_COMPATIBILITY.md](OPENAI_CHAT_COMPATIBILITY.md)). More detail is in
[CODING_TOOLS.md](CODING_TOOLS.md#aider).

## What works

Aider 0.86.2 passed 3 of 3 runs of the test task against gpt-oss-20b behind `virelo-coder`
([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)). Aider edits through text blocks
in the answer, not tool calls, so the gateway logs no tool calls for it.

## Connect

Aider reads its key from the environment, so nothing is written to its files:

```sh
virelo connect https://<your-server>          # once, with a Models only key
eval "$(virelo setup aider --env)"            # OPENAI_API_BASE and OPENAI_API_KEY
aider --model openai/virelo-coder --no-show-model-warnings
```

## Manual configuration

```sh
export OPENAI_API_BASE=https://<your-server>/v1
export OPENAI_API_KEY=vk_...                  # placeholder: your Models only key
aider --model openai/virelo-coder --no-show-model-warnings
```

`--no-show-model-warnings` stops Aider warning that it has no metadata for the alias.

## Verify

Run `virelo test`, then start Aider in a git repository and ask for a small change.

## Known limits

- Aider commits each change itself, with a message it writes.
- With `--auto-test --test-cmd "..."` it runs your tests after each change and keeps fixing while they fail.
