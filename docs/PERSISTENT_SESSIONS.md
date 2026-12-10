# Persistent sessions

A [coding session](CODING_SESSIONS.md) lives on the server, not in a browser tab or a terminal. Its
conversation, branch, worktree and checkpoints are kept until you delete the session. You can stop, close the
browser, and pick the session up later from another device, from the command line, or from an ACP editor.

This page is the short guide to that. The full reference is [CODING_SESSIONS.md](CODING_SESSIONS.md).

## What is kept

| Kept | Until |
| --- | --- |
| The conversation with the agent | the session is deleted. Session conversations are exempt from the workspace's conversation retention. |
| The branch `virelo/<title>-<id>` | the session is deleted, unless you keep it (`--keep-branch`) |
| The worktree (the files, including uncommitted work) | the session is archived; unarchiving recreates it |
| Checkpoints (git refs) | the session is deleted |

An agent turn keeps running on the server when you close the browser or the command line disconnects. Follow it
again with `virelo session watch`, which reconnects and resumes where it was.

## Picking a session up

```sh
virelo sessions                                  # sessions across the workspace's projects
virelo session list PROJECT                      # one project's sessions, most recently active first
virelo session show SESSION
virelo session watch SESSION                     # follow the current turn
virelo resume SESSION "Also add a test for leap years"
virelo session send SESSION "Run the whole test suite"
```

In the browser, open the project's **Sessions** tab. In an ACP editor with `virelo acp --remote`, the editor can
list a project's sessions, load one (its conversation is replayed) or resume one
([ACP_INTEGRATION.md](ACP_INTEGRATION.md#working-on-the-server---remote)).

## Pause, checkpoints, fork

- **Pause** stops the turn and saves a checkpoint. **Resume** starts the next turn.
- **Checkpoints** are saved automatically before and after each turn, and on pause, archive and fork. Restoring
  one saves the current state first, so a restore can be undone.
- **Fork** starts a new session from this one's files and finished turns, on a new branch.

```sh
virelo session pause SESSION
virelo session checkpoint SESSION -m "Before the refactor"
virelo session restore SESSION CHECKPOINT
virelo session fork SESSION --title "Try another approach"
```

## Archive and idle sessions

**Archive** removes the worktree to free disk space and keeps the branch, checkpoints and conversation.
**Unarchive** brings the worktree back. The nightly maintenance archives sessions nobody has used for
`VIRELO_CODING_SESSION_IDLE_DAYS` days (default 30; `0` turns it off). It never archives a session whose agent
is working.

## What does not persist

- **The local ACP agent** (`virelo acp` without `--remote`): its sessions last as long as the editor's agent
  process. Reloading an earlier one is not supported.
- **Terminals** opened in a session keep the variables they started with; a new terminal gets the current ones.
- **Background processes** are stopped when a session is archived ([PREVIEWS.md](PREVIEWS.md)).

## Limits

20 active sessions per project, 30 new sessions per user per hour. See
[CODING_SESSIONS.md](CODING_SESSIONS.md#limits-and-costs).
