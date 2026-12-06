# Coding sessions

A **coding session** is a piece of work on a code project. The agent does it, and you can follow it and step in.
Each session has three things of its own:

- **a conversation** with the coder agent;
- **a git branch**, `virelo/<title>-<id>`, made from the branch you choose;
- **a worktree**: a separate copy of the project's files on that branch, on the server.

Several sessions can run at once on the same project. They don't get in each other's way, and they don't touch
the project's own checkout, which you edit in the IDE. You can stop a session, close the browser and pick it up
later from another device or from the command line.

Sessions build on [code projects](CODING.md). Read that page first for the sandbox, roles and command policy.

## Using sessions

### In the browser

In a project's IDE (`/w/<workspace>/code/<project>`):

- **New session** (top bar, or the **Sessions** tab of the explorer):
  - give it a title;
  - pick the branch to start from (default: the one checked out);
  - optionally give a first instruction. The agent starts on it at once.
- The IDE then opens the session (`?session=<id>` in the address). Everything in the IDE works on the session's
  worktree: the file tree, editor, search, Changes panel, Run panel, terminal and history.
- The **session bar** above the editor shows:
  - the branch and the branch it started from;
  - whether the agent is working, done, stopped or failed;
  - whether there are uncommitted changes.

  It has these buttons:

  | Button | What it does |
  | --- | --- |
  | **Chat** | Opens the session's conversation, where you give instructions and watch the agent work. |
  | **Stop** | Ends the agent's current turn. |
  | **Changes** | Everything the session changed since it started, commits and uncommitted work together, as a diff. It also shows whether merging into the base branch as it is now would conflict, and in which files. |
  | **Checkpoints** | Saved states of the files (below). |

  The **⋯** menu has: rename, **Fork into a new session**, **Archive** and **Delete**.
- The **Sessions** tab lists the project's sessions, most recently active first, with their state. It also has a
  link back to the project's checkout.
- The chat header of a session's conversation links back to the session in the IDE.

### From the command line

The `virelo` command line ([SDK.md](SDK.md)) uses an API key:

```
virelo projects                                  # the workspace's coding projects
virelo session new PROJECT "Fix the date parser" --prompt "The tests in tests/test_dates.py fail; fix the bug."
virelo session list PROJECT [--status archived|all] [-q TEXT]
virelo session show SESSION
virelo session send SESSION "Also add a test for leap years"   # streams the answer
virelo session watch SESSION                     # follow the current turn (reconnects; resumes where it was)
virelo session stop | pause | resume SESSION
virelo session diff SESSION [--stat]             # changes since the start, conflicts with the base branch
virelo session checkpoints SESSION
virelo session checkpoint SESSION -m "Before the refactor"
virelo session restore SESSION CHECKPOINT
virelo session fork SESSION [--title ...]
virelo session archive | unarchive SESSION
virelo session delete SESSION [--keep-branch] [--yes]
virelo env list | set | unset PROJECT ...        # project variables (below)
```

`send`, `resume` and `new --prompt` stream the agent's answer and exit non-zero if the turn fails. Add
`--no-watch` to return at once. The same operations are in the Python SDK as `client.coding.*` (synchronous and
asyncio).

## Checkpoints

A checkpoint is a saved state of the session's files. It includes uncommitted and untracked files, and it
records the branch's commit at that moment. Checkpoints are kept as git refs (`refs/virelo/checkpoints/<session>/…`)
in the project's repository, not in a commit on the branch.

- **Automatic**:
  - before each of the agent's turns (`Before: <the instruction>`);
  - after each turn (`After the agent's turn`);
  - on **pause**, **archive** and **fork**.
- **By hand**: from the Checkpoints dialog, `virelo session checkpoint`, or the API.
- Saving when nothing has changed since the last checkpoint returns that one (`unchanged: true`) instead of
  making a copy.

**Restoring** a checkpoint puts the session's files and branch back as they were:

1. The current state is saved as a checkpoint first, so a restore can be undone by restoring that one.
2. The files are restored, including deleting files that did not exist then.
3. The branch is moved back to the commit it had then. Commits made after the checkpoint leave the branch. They
   are still in the checkpoint saved in step 1.

Restoring is refused while the agent is working: stop it first. So are fork, archive and delete.

## Fork, pause, archive, delete

- **Fork** starts a new session from this one's files as they are now, on a new branch. It copies the
  conversation (the finished turns), so the agent knows what was done. Use it to try two approaches side by side.
- **Pause** stops the current turn and saves a checkpoint. **Resume** starts the next turn, with an instruction
  or "continue where you left off".
- **Archive** saves a checkpoint, stops the session's [background processes](PREVIEWS.md) and removes the
  session's worktree, to free disk space. The branch, the
  checkpoints and the conversation stay. **Unarchive** recreates the worktree. If the branch has not moved since,
  it also brings back the files as they were when archived, uncommitted work included.
- **Idle sessions are archived automatically.** The nightly maintenance job archives active sessions that nobody
  has used for `VIRELO_CODING_SESSION_IDLE_DAYS` days (default 30; `0` turns it off). It never archives a session
  whose agent is working. The archive is audited as `coding.session.archive_idle`, done by Virelo. Session
  conversations are exempt from the workspace's conversation retention: they are kept until the session is
  deleted.
- **Delete** removes the worktree, the checkpoints, the conversation and the session's search index. It also
  deletes the branch, unless you keep it (`--keep-branch`, or the checkbox in the dialog). Keep it if you merged
  or pushed the work.

## Getting the work out

A session's branch is an ordinary branch of the project's repository, so every way of using a branch works:

- **GitHub**: open the session and use the GitHub dialog. It pushes the session's branch and opens a pull
  request ([CODING.md](CODING.md)). Only committed work is pushed. Ask the agent to commit, or commit from the
  Changes panel.
- **In the project**: in the project's checkout (no `?session=`), merge or check out the branch from the
  terminal, for example `git merge virelo/fix-the-date-parser-1a2b3c`.

Virelo has no merge button of its own. The **Changes** dialog and `virelo session diff` tell you beforehand
whether a merge into the base branch would conflict.

## Project variables

A project can hold up to 30 **environment variables**: API tokens, database URLs, feature flags. They are given
to:

- commands from the Run panel and `run_command` (the agent's tool);
- new terminals;

in the project's checkout and in every session.

- **Where**: Project settings → Variables, `virelo env`, or the API.
- **Names**: letters, digits and `_`, at most 64 characters, not starting with a digit. Names the sandbox
  relies on are refused: `PATH`, `HOME`, `LD_PRELOAD`, `GIT_*`, `VIRELO_*`, `SANDBOX_*` and a few more.
- **Values**:
  - at most 8 KB;
  - encrypted at rest with the installation's master key, bound to the project and the name;
  - **never returned** by the API: you can replace or remove a value, not read it back.
- **Secret** values (the default) are replaced by `****` in the output of commands that Virelo runs:
  - the Run panel;
  - the agent's `run_command`, so they don't end up in the conversation or in the model's context.

  Values shorter than 4 characters are not masked, because masking them would hide ordinary text.

**This is not a secret store.** Anything running in the sandbox can read the variables: the project's code,
the agent's commands, a terminal user. A program that prints a value in a changed form (encoded, split) is not
masked. Only add values that the project's code may use. Prefer tokens with narrow permissions.

- Who can do what: writers (editors, admins, owners) can set and remove variables; viewers see the names only.
- Changes are audited as `coding.env.set` and `coding.env.delete`, with the name but not the value.
- Commands started after a change get the new value. A terminal that is already open keeps the values it started
  with.

## Search by meaning in a session

The code index ([CODEBASE_INTELLIGENCE.md](CODEBASE_INTELLIGENCE.md)) works in a session too. The symbol index
lives in the session's worktree. The semantic vectors are kept per session, so one session's changes never show up
in another's search results. When a session's index is built, the vectors of files whose content is the same as
in the project's index are copied, not computed again. A new session can search by meaning almost at once.

## Limits and costs

| Limit | Value |
| --- | --- |
| Active sessions per project | 20. Archive one to start another. |
| New sessions per user | 30 per hour |
| Variables per project | 30, values up to 8 KB |
| Idle archive | after 30 days unused (`VIRELO_CODING_SESSION_IDLE_DAYS`) |

- All of a project's sessions run in **the project's sandbox**. They share its CPU, memory, process and disk
  limits ([CODING.md](CODING.md)). Several agents running commands at once on one project slow each other down.
  Agents on different projects don't.
- Each worktree is a full copy of the project's files. The git history is shared, not copied. Archive sessions
  you are not using.
- Each agent turn uses the chat model like any conversation. Turns from several sessions queue for the model's
  capacity together with everyone else's chats.

## Roles

| Role | Can |
| --- | --- |
| Viewer | List sessions, read their files, changes, checkpoints and conversations, and use search. |
| Editor, admin, owner | Everything: create sessions, send instructions, stop, pause, resume, checkpoint, restore, fork, archive, delete, and set variables. |

A session's conversation stays on its project. Detaching it, attaching another project, or deleting it from the
chat list is refused; delete the session instead. Changing the project's branch with checkout is refused in a
session, because a session's worktree stays on its own branch.

## API

All routes are under `/api`. Each one accepts the session cookie or an API key (`Authorization: Bearer vk_…`).
Models-only keys are refused.

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/code/projects/{id}/sessions` | `{title, base_branch?, branch?, prompt?}`, returns `201 {session, run?}`. `409` at 20 active sessions or when the checkout is not on a branch |
| GET | `/code/projects/{id}/sessions?status=active\|archived\|all&q=&limit=` | `q` searches titles, branches and messages |
| GET, PATCH, DELETE | `/code/sessions/{id}` | GET adds `worktree {present, head, dirty}` and `project`. PATCH `{title}`. DELETE `?keep_branch=true` keeps the branch |
| POST | `/code/sessions/{id}/messages` | `{content}`, returns `{message, run}`. Follow the run with `GET /runs/{run}/events` (Server-Sent Events, resumable with `Last-Event-ID`) |
| POST | `/code/sessions/{id}/cancel` | `{stopped}` |
| POST | `/code/sessions/{id}/pause` | `{stopped, checkpoint}` |
| POST | `/code/sessions/{id}/resume` | `{content?}`, returns `{message, run}` |
| GET | `/code/sessions/{id}/changes?patch=` | `{branch, base_branch, base_commit, files, summary, commits, conflicts (null when the base branch is gone), patch?, patch_truncated?}` |
| GET, POST | `/code/sessions/{id}/checkpoints` | POST `{message?}`, returns `{id, sha, at, message, unchanged}` |
| POST | `/code/sessions/{id}/checkpoints/{checkpoint}/restore` | `{restored, saved_before}` |
| POST | `/code/sessions/{id}/fork` | `{title?}`, returns the new session |
| POST | `/code/sessions/{id}/archive`, `/unarchive` | |
| GET | `/code/projects/{id}/env` | `[{name, secret, updated_at, updated_by}]`. Never the values |
| PUT, DELETE | `/code/projects/{id}/env/{name}` | PUT `{value, secret?}` |

Every project route (files, search, index, run, git, terminal) takes `?session=<id>` to work on that session's
worktree instead of the project's checkout. With `session`:

- `git/checkout` is refused, and so is `git/branch` with `checkout: true`;
- an archived session answers `409`;
- a session of another project answers `404`.

Audited actions:

- `coding.session.create`, `rename`, `cancel`, `pause`, `checkpoint`, `restore_checkpoint`, `fork`, `archive`,
  `unarchive`, `delete` and `archive_idle`;
- `coding.env.set` and `coding.env.delete`;
- terminals opened in a session carry `coding_session` in their audit detail.

## How it works

- **Worktrees.** A session's worktree is a `git worktree` at `/workspace/.git/virelo/worktrees/<session>` inside
  the project's sandbox volume. It lives inside the `.git` directory, so it never shows up in the project's file
  tree. The file helpers, the code index and commands get the worktree as their root. The terminal starts there.
- **Checkpoints.** A checkpoint is made with a temporary index:
  1. `GIT_INDEX_FILE` points at a temporary file, and `git add -A` stages every file into it;
  2. `write-tree` saves that index as a tree;
  3. `commit-tree` makes a commit of that tree whose parent is the branch's head;
  4. the commit is stored under a ref named by the time in nanoseconds.

  The session's own index and branch are not touched.
- **Conflicts.** `git merge-tree --write-tree` merges the session's current state (a checkpoint commit) with the
  base branch as it is now, without touching any worktree.
- **The agent.** A session's conversation is linked to the project and to the session. The coder agent's tools
  work in the session's worktree. The automatic checkpoints are taken in the chat workflow's existing activities,
  at the start and end of each turn. A failed checkpoint is logged; it never fails the turn.
- **Variables.** Values are decrypted only when a command or terminal starts. They are passed to `sandboxd` in
  the request, as environment variables of that one process (for a terminal, a request header). They are not
  written into the sandbox's files or into its container definition.

## Not covered yet

- **A preview URL in the browser**: a session's dev server opens on your own computer with `virelo preview`
  ([PREVIEWS.md](PREVIEWS.md)), not at an address on Virelo.
- **Comparing alternatives automatically**: the same instruction run in several sessions and the best kept. Fork
  to try alternatives by hand. Splitting one goal between several agents, with their work merged, is what
  [coding teams](CODING_TEAMS.md) do.
- **A merge button**: sessions are not merged into your branch inside Virelo. See
  [Getting the work out](#getting-the-work-out). (Teams merge their tasks into the team's own branch.)
- **Per-session variables**: variables belong to the project and are the same in every session.
- **Resource limits per session**: limits are per project sandbox and shared by its sessions.

## Testing

- **Unit**:
  - `backend/tests/unit/test_coding_sessions_git.py` runs the git operations against real git: create,
    checkpoint, restore, changes and conflicts, fork, archive and unarchive, delete;
  - `test_coding_env.py` covers variable names, encryption and masking.
- **RLS**: `tests/sql/rls_coding.sql` covers sessions and variables for members, viewers and other workspaces.
- **End to end**: `infrastructure/tests/e2e.sh tests/e2e/test_coding_sessions.py`. It covers:
  - the worktree and branch, with the checkout untouched;
  - variables in commands and terminals, masked;
  - changes and conflicts, checkpoints and restore;
  - the agent in a session, with automatic checkpoints;
  - fork, archive and unarchive, and the idle archive;
  - search in a session;
  - viewers and other workspaces;
  - the chat routes that must refuse;
  - deletion.
- **SDK and command line**:
  - `sdk/python/tests/test_coding.py` runs against a fake API;
  - `infrastructure/tests/sdk-live.sh` runs `test_live.py` and `test_coding_live.py` against the server, in a
    throwaway container with a throwaway account.
- **sandboxd**: `services/sandboxd/tests/test_api.py` covers the terminal's working directory and environment.
  CI runs it.
