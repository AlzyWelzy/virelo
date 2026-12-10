# The `virelo` command line: signing in and connecting tools

The `virelo` command comes with the Python SDK (`pip install virelo`, from `sdk/python`). This page covers
signing in, connecting coding tools and editors, models, checks, workspaces and sessions. Chat, uploads, jobs,
sessions and teams are in [SDK.md](SDK.md), and each tool's configuration is in
[CODING_TOOLS.md](CODING_TOOLS.md).

Inference never runs on your computer. The CLI only talks to your Virelo server.

## Two keys

Both are created under **Settings → API keys** in Virelo ([API_KEY_SECURITY.md](API_KEY_SECURITY.md)).

| Key | Command | Used by |
| --- | --- | --- |
| **Full API** | `virelo login` | the CLI's own commands: sessions, teams, jobs, workspaces, chat |
| **Models only** | `virelo connect URL` | coding tools and editors, `virelo acp`, `virelo models`, `virelo test` |

Coding tools and editors are only ever given the models key: `virelo connect --print-key` and
`virelo connect TOOL` never fall back to the account key, so a tool cannot reach your files, chats or settings.
The CLI's own model commands (`virelo models`, `virelo test`, `virelo acp`) can use the account key when no
models key is saved, because the model gateway accepts it too.

Both keys are kept in the **system keychain**: the macOS Keychain, the Windows Credential Manager, or the
Secret Service on a Linux desktop. Without a keychain, for example on a server with no desktop session, they go
in the CLI config file instead (`~/.config/virelo/config.json`, readable by you only). The CLI never prints a key.
The one exception is `virelo connect --print-key`, which tools call to read the models key.

## Commands

```sh
virelo login https://virelo.example.org     # asks for a Full API key, checks it, keeps it in the keychain
virelo connect https://virelo.example.org   # asks for a Models only key, checks it, keeps it in the keychain
virelo connect claude                       # set up a tool: claude, codex, vscode, continue, aider, cline, roo,
                                            #   opencode, kilo, qwen-code, openhands
virelo connect codex --print                # show what it would write, change nothing
virelo models                               # the aliases your key can use; * marks the default
virelo model use virelo-reasoner            # the default model for `connect TOOL`, `setup` and `acp`
virelo model                                # show the default
virelo status                               # server, account, models key, default model, tools set up
virelo test                                 # check everything end to end, with a short answer from the model
virelo workspace list                       # also: virelo workspaces
virelo workspace create "Side project" --use
virelo workspace use WORKSPACE_ID           # the default for commands that take --workspace
virelo sessions                             # coding sessions across the workspace's projects
virelo resume SESSION ["what to do next"]   # the session agent's next turn, streamed
virelo cancel ID                            # stop a session's turn, a team, a job or a chat turn
virelo disconnect codex                     # undo one tool's setup
virelo disconnect                           # remove both keys from this computer
```

### `virelo connect TOOL`

If no models key is saved yet, it first asks for the URL and a models key (without a terminal to ask in, it
stops and says to run `virelo connect URL` or pass `--key`). Then it writes the tool's
configuration, as `virelo setup TOOL` does:

- It never writes the key into the tool's files.
  - Tools that can run a command for their key run `virelo connect --print-key`.
  - For tools that read the key from an environment variable, it prints the `export` lines that fill the
    variable from the keychain. Use them with `eval "$(virelo setup TOOL --env)"`.
- It backs up a file that exists before changing it (`<name>.virelo-backup-<time>`). It adds or replaces only
  Virelo's part, such as the `virelo` provider in OpenCode's file, and leaves the rest as it was.
- Claude Code and Codex get files of their own: `~/.claude/virelo-settings.json`, used with `--settings`, and
  the `virelo` profile of Codex. Your own settings files are not touched.
- A file it cannot read safely is left alone, and the command shows what to add by hand. This applies to a
  JSON file with comments, and to Continue's own `config.yaml`.

Two editors are set up differently:

- **`vscode`**: the [Virelo extension](VS_CODE_EXTENSION.md) for inline completion. Nothing is written to VS Code's
  files. The command prints the two variables the extension reads, `VIRELO_BASE_URL` and
  `VIRELO_INFERENCE_KEY` (the second filled from the keychain), for the shell you start `code` from. You can
  also run **Virelo: Connect to a Virelo server** in VS Code, which keeps the key in VS Code's secret storage.
  You install the extension yourself, from the `.vsix` on each release. For an agent inside VS Code, use
  `virelo connect continue` or `virelo connect cline`.
- **`roo`**: Roo Code keeps its provider settings in VS Code's extension storage, which the CLI cannot set
  safely. The command prints what to enter in Roo Code's settings panel. Roo Code's repository was archived
  after 3.54.0 ([CODING_TOOLS.md](CODING_TOOLS.md#roo-code-vs-code)).

### `virelo disconnect`

- `virelo disconnect TOOL` removes the files that `connect TOOL` made, keeping each as a backup, and removes
  Virelo's entry from files you share with Virelo, after a backup. Some settings it cannot tell apart from
  yours: Qwen Code's auth type, Cline's own copy of the key, Roo Code's panel. For those it says what to
  change.
- `virelo disconnect` removes the account key and the models key from the keychain and the config file. Tools
  that ask `virelo connect --print-key` then stop working until you connect again. The command lists the tools
  that are still set up.

### `virelo status` and `virelo test`

`status` shows:

- whether the server is ready (`/api/health/ready`);
- whose account the key belongs to;
- where each key is kept, and whether the server accepts it;
- how many model aliases the key can use;
- the default model and workspace;
- which tools have Virelo's configuration on this computer.

`test` checks the same things, then asks the default model (or `--model`) for a one-word answer and reports
how long it took. It exits 1 if any check fails, so it can be used in scripts.

### `virelo cancel ID`

It works out what the id belongs to: a coding session (it stops the current turn), a team (it cancels the
team), a background job, or a chat turn. `--kind session|team|job|run` skips the guessing. Files and results
stay as they are.

## Where things are kept

| What | Where |
| --- | --- |
| Account key | keychain entry `virelo` / `<url> account`, or `api_key` in the config file |
| Models key | keychain entry `virelo` / `<url>`, or `inference_key` in the config file |
| Server, default model, default workspace | `~/.config/virelo/config.json` (`VIRELO_CONFIG` moves it) |

`VIRELO_BASE_URL`, `VIRELO_API_KEY`, `VIRELO_INFERENCE_KEY` and `VIRELO_WORKSPACE` take precedence over what is
saved, for CI and containers. Tools are given only `VIRELO_INFERENCE_KEY`, never `VIRELO_API_KEY`.

## How it was tested

- `sdk/python/tests/test_account.py` drives every command above against a fake API and a fake keychain:
  - where each key goes (keychain, or the private file);
  - a models-only key used to log in is refused with an explanation;
  - tools set up, the user's own files left alone, backups made, and setups undone;
  - the default model, and non-chat models refused as the default;
  - status and test, passing and failing;
  - workspaces, sessions across projects, resume, and cancel finding what an id is.

  Every test checks that no key appears in the output.
- `sdk/python/tests/test_setup_tools.py` covers each tool's configuration. Every tool configuration is also run
  against a real server by `infrastructure/tests/clients/clients.sh` ([CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md)).
- `sdk/python/tests/test_cli_live.py` runs the commands against a real server, through its public URL and
  with a throwaway account: `infrastructure/tests/sdk-live.sh` ([SDK.md](SDK.md)).
