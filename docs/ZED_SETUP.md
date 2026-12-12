# Zed setup

Zed can run Virelo's coding agent, `virelo acp`, through the Agent Client Protocol. The full guide is
[ACP_INTEGRATION.md](ACP_INTEGRATION.md).

`virelo connect` has no `zed` target: Zed starts `virelo acp` itself, from its settings.

## What works

- `virelo acp` (the agent works on your local project) and `virelo acp --remote` (the agent works in a
  [coding session](PERSISTENT_SESSIONS.md) on the server).
- Both are tested with the official ACP client library, and `virelo acp` against a live model
  ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#virelos-own-agent-for-acp-editors)).
- Tested inside Zed 1.32 on Linux (2026-12-12): both agents appear under **External Agents**; the local agent
  reads files, shows each edit's diff in the permission card, applies it through Zed's review bar (Keep / Reject),
  leaves the file alone when you reject, and runs commands in Zed's terminal; the remote agent's turn is
  committed on the session branch on the server, and Zed says the change is not in your local files
  ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md#virelos-own-agent-for-acp-editors)). Not tried on macOS or
  Windows.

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

- Local agent: sessions last as long as the agent process; reloading an earlier one is not supported (if the
  agent process ends, Zed says "Loading or resuming sessions is not supported by this agent": start a new
  thread). Only stdio MCP servers are used.
- Zed keeps one agent process for all threads; after upgrading the `virelo` command, restart Zed so it starts
  the new version.
- Remote agent: Zed's MCP servers, file system, terminal and modes are not passed to the server.
- Zed's own edit predictions and its language-model providers have not been tested against the gateway.
