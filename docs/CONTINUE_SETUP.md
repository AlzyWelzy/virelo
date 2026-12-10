# Continue setup

Continue talks to Virelo through OpenAI Chat Completions
([OPENAI_CHAT_COMPATIBILITY.md](OPENAI_CHAT_COMPATIBILITY.md)). More detail is in
[CODING_TOOLS.md](CODING_TOOLS.md#continue-command-line-and-editors).

## What works

The Continue CLI (`cn`) 1.5.47 passed 3 of 3 runs of the test task against gpt-oss-20b behind `virelo-coder`
([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)). The VS Code and JetBrains
extensions read the same `config.yaml`, but have not been tested against Virelo.

## Connect

```sh
virelo connect https://<your-server>          # once, with a Models only key
virelo connect continue
eval "$(virelo setup continue --env)"         # fills VIRELO_API_KEY from the keychain
cn
```

It creates `~/.continue/config.yaml` when there is none. It does not edit an existing one; it prints the model
entry to add instead.

## Manual configuration

Add to the `models:` list of `~/.continue/config.yaml`:

```yaml
models:
  - name: Virelo (virelo-coder)
    provider: openai
    model: virelo-coder
    apiBase: https://<your-server>/v1
    apiKey: ${{ secrets.VIRELO_API_KEY }}
    roles: [chat, edit, apply]
    capabilities: [tool_use]
```

Continue fills `${{ secrets.VIRELO_API_KEY }}` from the environment variable of that name, or from
`~/.continue/.env`.

## Verify

```sh
virelo test
cn -p "Say hello"
```

## Known limits

- Do not share `cn --verbose` logs (`~/.continue/logs/cn.log`): Continue 1.5.47 writes the API key into them.
- Continue's autocomplete role is not configured by `virelo connect`, and it has not been tested against
  `virelo-autocomplete`. For inline completion in VS Code, use the [Virelo extension](VS_CODE_EXTENSION.md).
