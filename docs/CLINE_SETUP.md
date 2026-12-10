# Cline setup

Cline talks to Virelo through OpenAI Chat Completions
([OPENAI_CHAT_COMPATIBILITY.md](OPENAI_CHAT_COMPATIBILITY.md)). More detail is in
[CODING_TOOLS.md](CODING_TOOLS.md#cline-command-line).

## What works

The Cline CLI 3.0.76 passed 3 of 3 runs of the test task against gpt-oss-20b behind `virelo-coder`
([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)). The VS Code extension takes the
same values but has not been tested against Virelo.

## Connect

```sh
virelo connect https://<your-server>      # once, with a Models only key
virelo connect cline                      # prints the command below
cline auth -p openai -b https://<your-server>/v1 -m virelo-coder -k "$(virelo connect --print-key)"
cline
```

`-p openai` is Cline's OpenAI-compatible provider. Cline then keeps the key in its own settings (`~/.cline`).

## Manual configuration

In the VS Code extension, choose the provider **OpenAI Compatible** and enter:

| Setting | Value |
| --- | --- |
| Base URL | `https://<your-server>/v1` |
| API Key | your Models only key (`vk_...`, a placeholder), or the output of `virelo connect --print-key` |
| Model ID | `virelo-coder` |

## Verify

Run `virelo test`, then give Cline a small task. The requests appear in the gateway's request log with Cline's
client name.

## Known limits

- Cline stores its own copy of the key. `virelo disconnect cline` cannot remove it; it tells you to change it in
  Cline.
- Results depend on the model behind the alias.
