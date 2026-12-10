# Claude Code setup

Claude Code talks to Virelo through Anthropic's Messages API, which the gateway serves under `/anthropic`
([ANTHROPIC_MESSAGES_COMPATIBILITY.md](ANTHROPIC_MESSAGES_COMPATIBILITY.md)). More detail is in
[CODING_TOOLS.md](CODING_TOOLS.md#claude-code).

The model behind the aliases is an open-weight model (gpt-oss-20b on the reference server), not a Claude model.
Claude Code itself is not free software; it is covered because many people already use it.

## What works

Claude Code 2.1.337 passed 3 of 3 runs of the test task against gpt-oss-20b behind `virelo-coder`: it read,
edited and ran tests over several steps ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#coding-tools-and-ide-clients)).

Claude Code can also use Virelo's MCP server as a tool source: see [MCP_INTEGRATION.md](MCP_INTEGRATION.md).

## Connect

```sh
virelo connect https://<your-server>      # once, with a Models only key
virelo connect claude                     # writes ~/.claude/virelo-settings.json
claude --settings ~/.claude/virelo-settings.json
```

Your own `~/.claude/settings.json` is not changed; Virelo is used only when you pass `--settings`. An alias such
as `alias vclaude='claude --settings ~/.claude/virelo-settings.json'` helps. `--model virelo-reasoner` picks
another alias.

## Manual configuration

```json
{
  "apiKeyHelper": "virelo connect --print-key",
  "env": {
    "ANTHROPIC_BASE_URL": "https://<your-server>/anthropic",
    "ANTHROPIC_MODEL": "virelo-coder",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "virelo-coder-fast",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  }
}
```

Without the helper, set `ANTHROPIC_BASE_URL` and put the key in `ANTHROPIC_AUTH_TOKEN` (sent as
`Authorization: Bearer`) or `ANTHROPIC_API_KEY` (sent as `x-api-key`). The gateway accepts both.

## Verify

```sh
virelo test
claude --settings ~/.claude/virelo-settings.json -p "Say hello"
```

## Known limits

- Web search and other tools Anthropic runs on its own servers are not available.
- Claude Code's prompts are written for Claude models; results depend on the model behind the alias.
