# JetBrains IDEs setup

JetBrains IDEs (with AI Assistant) can run Virelo's coding agent, `virelo acp`, through the Agent Client
Protocol. The full guide is [ACP_INTEGRATION.md](ACP_INTEGRATION.md).

`virelo connect` has no `jetbrains` target: the IDE starts `virelo acp` itself, from its ACP configuration.

## What works

- `virelo acp` (the agent works on your local project) and `virelo acp --remote` (the agent works in a
  [coding session](PERSISTENT_SESSIONS.md) on the server).
- Both are tested with the official ACP client library, and `virelo acp` against a live model
  ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#virelos-own-agent-for-acp-editors)).
- **Not yet tested inside a JetBrains IDE's own user interface.**

## Connect

```sh
pipx install "virelo @ git+https://github.com/AlzyWelzy/virelo#subdirectory=sdk/python"
virelo connect https://<your-server>      # for virelo acp: a Models only key
virelo login https://<your-server>        # for virelo acp --remote: a Full API key
which virelo                              # the full path, for the configuration below
```

## Manual configuration

`~/.jetbrains/acp.json` (AI Chat menu → **Add Custom Agent** creates it):

```json
{
  "agent_servers": {
    "Virelo": { "command": "/full/path/to/virelo", "args": ["acp"], "env": {} },
    "Virelo (server)": { "command": "/full/path/to/virelo", "args": ["acp", "--remote"], "env": {} }
  }
}
```

`"args": ["acp", "--model", "virelo-reasoner"]` uses another alias. Instead of `virelo connect`, you can set
`VIRELO_BASE_URL` and `VIRELO_INFERENCE_KEY` in `env`, but then the key is in the file.

## Verify

Run `virelo connect --status`, then pick **Virelo** in AI Chat and ask a question about the project.

## Known limits

- Local agent: sessions last as long as the agent process; reloading an earlier one is not supported. Only stdio
  MCP servers are used.
- Remote agent: the IDE's MCP servers, file system, terminal and modes are not passed to the server.
- Inline completion in JetBrains IDEs from Virelo is not available; the Virelo extension is for VS Code only.
