# Roo Code setup

Roo Code is a VS Code extension that talks to Virelo through OpenAI Chat Completions
([OPENAI_CHAT_COMPATIBILITY.md](OPENAI_CHAT_COMPATIBILITY.md)). More detail is in
[CODING_TOOLS.md](CODING_TOOLS.md#roo-code-vs-code).

## What works

Roo Code 3.54.0 in VS Code 1.120.0 passed 2 of 2 runs of the test task against gpt-oss-20b behind
`virelo-coder` ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)).

## Connect

Roo Code keeps its settings in VS Code's extension storage, which the command line cannot set safely.
`virelo connect roo` only prints the values to enter:

```sh
virelo connect https://<your-server>      # once, with a Models only key
virelo connect roo
```

## Manual configuration

In Roo Code's settings:

| Setting | Value |
| --- | --- |
| API Provider | OpenAI Compatible |
| Base URL | `https://<your-server>/v1` |
| API Key | your Models only key (`vk_...`, a placeholder), or the output of `virelo connect --print-key` |
| Model | `virelo-coder` |

## Verify

Run `virelo test`, then give Roo Code a small task and check that it edits a file.

## Known limits

- Roo Code's repository was archived after 3.54.0 (May 2026), so it gets no more fixes.
- 3.54.0 does not work in recent VS Code releases: in VS Code 1.149 it stops with "Could not find ripgrep
  binary". It was tested in VS Code 1.120.0.
- `virelo disconnect roo` cannot change Roo Code's panel; clear the settings there yourself.
