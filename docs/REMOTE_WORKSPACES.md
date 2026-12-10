# Remote workspaces

With Virelo, the code an agent works on can live on the server instead of your computer. Each code project has
its own sandbox on the server, and each [coding session](CODING_SESSIONS.md) gets its own worktree and branch
inside it. You reach that remote copy from the browser, the command line or an ACP editor. Nothing has to be
installed or run on your computer except the `virelo` command line.

This page is a short guide to working that way. The details are in [CODING.md](CODING.md) (projects and the
sandbox) and [CODING_SESSIONS.md](CODING_SESSIONS.md) (sessions).

A note on words: a Virelo **workspace** (`virelo workspace list`) is a group of people and their data, not a
folder of code. The code lives in **code projects** inside a workspace.

## What runs where

| Piece | Where |
| --- | --- |
| The project's files and git repository | the project's sandbox volume on the server |
| A session's files | a `git worktree` of the project, on its own branch `virelo/<title>-<id>`, in the same sandbox |
| Commands, tests, terminals, dev servers | the project's sandbox, with its CPU, memory, process and disk limits ([CODING.md](CODING.md#sandbox-limits)) |
| The agent and the model | the server |
| Your computer | a browser, or the `virelo` command line, or an ACP editor with `virelo acp --remote` |

## Ways in

- **Browser**: the project's IDE at `/w/<workspace>/code/<project>`. With `?session=<id>`, the file tree, editor,
  search, terminal and Run panel all work on the session's worktree.
- **Command line** ([VIRELO_CLI.md](VIRELO_CLI.md)): sign in once with a Full API key, then work with sessions.

  ```sh
  virelo login https://<your-server>
  virelo projects
  virelo session new PROJECT "Fix the date parser" --prompt "The tests in tests/test_dates.py fail; fix the bug."
  virelo session diff SESSION --stat
  ```

- **ACP editors** (Zed, JetBrains IDEs, Neovim, Emacs): `virelo acp --remote` relays the editor's agent panel to a
  session on the server ([ACP_INTEGRATION.md](ACP_INTEGRATION.md#working-on-the-server---remote)). Your local
  files are not changed; the editor shows what each turn changed on the branch.
- **Dev servers**: start them in the sandbox and open them on your computer with `virelo preview`
  ([PREVIEWS.md](PREVIEWS.md)).

## Getting the work back

A session's branch is an ordinary git branch. Push it and open a pull request from the IDE's GitHub dialog, or
merge it in the project's checkout ([CODING_SESSIONS.md](CODING_SESSIONS.md#getting-the-work-out)). To edit
locally, pull the branch from GitHub after it has been pushed.

## Limits

- **No SSH or remote file system.** There is no SSH access to the sandbox and no way to mount it in a local
  editor (no VS Code Remote, no JetBrains Gateway). Use the web IDE, the command line or `virelo acp --remote`.
- **No preview URL on Virelo**: previews open on your own computer with `virelo preview`.
- **Shared resources**: all sessions of a project share its sandbox's limits.
- **Variables are per project**, not per session ([CODING_SESSIONS.md](CODING_SESSIONS.md#project-variables)).
- `virelo acp --remote` does not pass the editor's MCP servers, file system, terminal or modes to the server.
