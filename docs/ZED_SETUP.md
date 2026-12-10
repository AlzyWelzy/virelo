# Zed setup

Zed can run Virelo's coding agent, `virelo acp`, through the Agent Client Protocol. The full guide is
[ACP_INTEGRATION.md](ACP_INTEGRATION.md).

`virelo connect` has no `zed` target: Zed starts `virelo acp` itself, from its settings.

## What works

- `virelo acp` (the agent works on your local project) and `virelo acp --remote` (the agent works in a
  [coding session](PERSISTENT_SESSIONS.md) on the server).
- Both are tested with the official ACP client library, and `virelo acp` against a live model
  ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#virelos-own-agent-for-acp-editors)).
- **Not yet tested inside Zed's own user interface.**

## Connect

```sh
pipx install "virelo @ git+https://github.com/AlzyWelzy/virelo#subdirectory=sdk/python"
virelo connect https://<your-server>      # for virelo acp: a Models only key
virelo login https://<your-server>        # for virelo acp --remote: a Full API key
```

## Manual configuration

In Zed's `settings.json` (Agent Panel → settings → External Agents → Add Custom Agent):

```json
{
  "agent_servers": {
    "Virelo": { "type": "custom", "command": "virelo", "args": ["acp"], "env": {} },
    "Virelo (server)": { "type": "custom", "command": "virelo", "args": ["acp", "--remote"], "env": {} }
  }
}
```

If Zed does not find `virelo`, give the full path (`which virelo`). `"args": ["acp", "--model",
"virelo-reasoner"]` uses another alias.

## Verify

Run `virelo connect --status`, then pick **Virelo** in the Agent Panel's new-thread menu and ask about the
project.

## Known limits

- Local agent: sessions last as long as the agent process; reloading an earlier one is not supported. Only stdio
  MCP servers are used.
- Remote agent: Zed's MCP servers, file system, terminal and modes are not passed to the server.
- Zed's own edit predictions and its language-model providers have not been tested against the gateway.
