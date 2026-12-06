# Coding agent for editors (Agent Client Protocol)

`virelo acp` is a coding agent that editors speaking the [Agent Client Protocol](https://agentclientprotocol.com)
(ACP) can start: Zed, JetBrains IDEs, Neovim (CodeCompanion) and Emacs (agent-shell). It runs on your computer
and works in the project you have open. It reads and searches files, edits them, and runs commands there. The
model runs on your Virelo server and is reached through the [model gateway](MODEL_GATEWAY.md).

## Set up

1. Install the command line (Python 3.10 or newer):

   ```sh
   pipx install "virelo @ git+https://github.com/AlzyWelzy/virelo#subdirectory=sdk/python"
   ```

2. In Virelo, open **Settings → API keys** and create a key with access **Models only**. You can limit it to
   the models and endpoints it needs, set an expiry and a daily token limit.
3. Connect once:

   ```sh
   virelo connect https://virelo.example.org
   ```

   It asks for the key, checks it against the server and lists the models the key can use. The key goes into
   the operating system's keychain: macOS Keychain, Windows Credential Manager, or the Secret Service on
   Linux desktops. On a machine without one, such as a server with no desktop session, it goes into
   `~/.config/virelo/config.json`, which only you can read. The command says which one it used.
   `virelo connect --status` tests the saved connection; `virelo connect --forget` removes the key.

Instead of `virelo connect`, you can set `VIRELO_BASE_URL` and `VIRELO_INFERENCE_KEY` in the environment the
editor starts the agent with.

## Editors

The editor starts `virelo acp` itself. If the editor does not find it, give the full path: `which virelo` on
macOS and Linux, `where virelo` on Windows. `virelo acp --model virelo-reasoner` uses another model alias. The
aliases are listed in [MODEL_GATEWAY.md](MODEL_GATEWAY.md#model-aliases).

**Zed**: in `settings.json` (Agent Panel → settings → External Agents → Add Custom Agent):

```json
{
  "agent_servers": {
    "Virelo": { "type": "custom", "command": "virelo", "args": ["acp"], "env": {} }
  }
}
```

Then pick **Virelo** in the Agent Panel's new-thread menu.

**JetBrains IDEs** (AI Assistant): `~/.jetbrains/acp.json`. You can create it from the AI Chat menu with
**Add Custom Agent**:

```json
{
  "agent_servers": {
    "Virelo": { "command": "/full/path/to/virelo", "args": ["acp"], "env": {} }
  }
}
```

**Neovim** ([CodeCompanion](https://codecompanion.olimorris.dev/configuration/adapters-acp)): define an ACP
adapter whose command is `{ "virelo", "acp" }`. Follow that page's custom-adapter example and set
`commands = { default = { "virelo", "acp" } }`.

**Emacs** ([agent-shell](https://github.com/xenodium/agent-shell)): make an agent configuration with
`agent-shell-make-agent-config` and the command `virelo acp`. The option names are described in
`C-h f agent-shell-make-agent-config`.

## What the agent can do

| Tool | What it does | Asks first |
| --- | --- | --- |
| read_file, list_directory, search | Read, list and search (regular expressions) the project | no |
| write_file, edit_file | Create or change files. The editor shows each change as a diff | yes, except in *Accept edits* mode |
| run_command | Run a shell command in the project folder (10 minutes at most) | yes |
| tools of MCP servers the editor passes | Whatever the server offers | yes |

- **Permission**: every edit, command and MCP tool call asks the editor first. You can allow or reject once, or
  always for the rest of the session. The session's mode changes this:
  - *Ask* (the default) asks for everything.
  - *Accept edits* edits files without asking but still asks before commands.
  - *Read only* offers no editing or command tools at all.
- **Paths outside the project folder are refused**, whatever the model asks for. Folders the editor adds to the
  session count as part of it.
- **Through the editor**: when the editor offers it, files are read through the editor, so unsaved changes are
  seen. Files are also written through it, and commands run in the editor's terminal, where you can watch them.
  Otherwise the agent does these itself.
- **Project instructions**: an `AGENTS.md` (or `CLAUDE.md`) at the project root is given to the model.
- **MCP servers**: stdio MCP servers the editor passes in a new session are started and their tools offered to
  the model. HTTP and SSE MCP servers are not supported; the agent says so in its capabilities.
- **Cancel**: stopping a turn in the editor stops the model and any running command. The conversation stays
  usable.
- Sessions live as long as the agent process. Reloading an earlier session is not supported.

## Usage and limits

Each model request goes through the gateway. It counts toward your daily allowance and the key's own limits,
and is logged in the request log (tokens and timing, never the content). The requests carry the ACP session's
id, so one session's requests can be grouped. If the server is busy or a limit is reached, the agent reports
the server's message in the editor.

## How it was tested

- `sdk/python/tests/test_acp.py`: the official ACP client library
  ([agent-client-protocol](https://pypi.org/project/agent-client-protocol/) 1.1, the protocol's reference
  schema) starts `virelo acp` and validates every message. Against a scripted model, it checks:
  - edits through the editor with diffs, and the permission prompts;
  - the allow-always and reject choices;
  - refusal of paths outside the project, and the read-only mode;
  - commands run locally and in the editor's terminal;
  - stdio MCP tools;
  - cancellation, and the error messages.
- `sdk/python/tests/test_acp_live.py`, run against a live server with gpt-oss-20b behind `virelo-coder`: the
  agent fixed a bug in a small project, ran its test through the permission flow and reported the result.
- Not yet tested inside each editor's own user interface. [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md)
  records which clients have been tried.
