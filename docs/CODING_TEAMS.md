# Coding teams

A **coding team** is a group of coding agents working on one goal in a project. The goal is split into tasks,
and each task goes to its own agent. Each agent works in its own [coding session](CODING_SESSIONS.md), on its
own branch. When an agent finishes, Virelo:

1. checks that it changed only the files its task owns;
2. has a reviewer model read its changes;
3. merges its branch into the team's branch.

Once every task is merged, a QA agent checks the whole result on the team's branch. It can also run a command
you give, such as the tests.

The team runs on the server. You can close the browser, and you can follow it from another device or from the
command line. The project's checkout and the branch you started from are never changed. The result is a branch,
`virelo/team-<name>-<id>`, for you to read and merge ([Getting the work out](CODING_SESSIONS.md#getting-the-work-out)).

## Using teams

### In the browser

In the IDE, open **Teams** in the side panel and choose **New team**.

1. Give a name and the goal.
2. Choose:
   - the branch to start from;
   - how many agents may work at once (1 to 4);
   - whether each task's changes are reviewed;
   - an optional **QA command**;
   - under **Models**, a model for any role (see [Models per role](#models-per-role)).
3. Choose how the work starts:
   - Leave **Let me read the plan before the agents start** ticked to see the tasks first. You can edit the plan
     as JSON, then choose **Start**.
   - Untick it to start at once.
   - Tick **I'll give the tasks myself** to write the plan instead of having it planned.

The team's window shows each task's state, the agent's summary, the reviewer's notes, the files it changed, and
a link to its session. In the session you can read the conversation, look at the files, or step in.

When the team stops with **Needs attention**, choose one of these:

- **Retry** runs a failed, blocked or cancelled task again from the start, in a new session.
- **Approve anyway** merges a failed task's changes as they are. Use it when you disagree with the reviewer.
  Files put back because the task does not own them stay put back; the agent's version is still in the task
  branch's history, in the commit before "Put back files … does not own".
- **Carry on** continues the team after you changed something by hand.
- **Run QA again** re-checks the result after you fixed things on the team's branch (**Open the team's branch**).

When the work is what you want, choose **Merge into your branch** (see [Merging into your branch](#merging-into-your-branch)).

### Several attempts at one task

Give a task `"attempts": 2` or `3` in the plan, and that many agents do it at once, each in its own session and
on its own branch, with the same instructions. Once all of them have finished:

1. attempts whose turn failed, that changed files the task does not own, or that changed nothing are dropped;
2. if one attempt is left, it is kept; if several are left, the reviewer compares their diffs and summaries and
   keeps the best (its reason is shown on the task);
3. the kept attempt goes on like any task: review, merge.

If no attempt is usable as it is, the team carries on with the first that finished its turn, as with one agent:
it is asked to put back files it does not own, or to make its changes. Every attempt is an agent at work: a task
with 3 attempts uses 3 of the team's agents at once (it still starts when nothing else runs, whatever the
limit), 3 coding sessions, and 3 times the tokens. The attempts' sessions stay, to compare by hand.

### Models per role

Each role can use its own model: the task roles (`backend`, `frontend`, …), the `planner`, the `reviewer` (who
also compares attempts) and `integration` (conflicts and QA). A value is `local`, or one of the workspace's
external models (**AI providers**, [EXTERNAL_PROVIDERS.md](EXTERNAL_PROVIDERS.md)). Roles left out use the
workspace default, like any conversation.

- An external model must be enabled and usable when the team is created or its models are changed, and you
  must have confirmed once (in a chat) that messages then leave the server: the agents send that provider the
  code they read, their messages and tool results.
- If a role's external model stops being usable while the team works (an administrator switched providers off,
  the key was removed), the team stops with an error saying which.
- Change the models of a team that is not at work with **Models** in its window. New sessions use them; a
  session that already exists keeps its model: change it in that session.

### Merging into your branch

**Merge into your branch** (`POST /code/teams/{id}/merge`, `virelo team merge TEAM`) merges the team's branch
into the branch you choose, by default the one it started from:

- **Merge commit** (default) keeps each task's commits; **squash** makes one commit with all the changes.
- When the project's checkout is on that branch, the merge happens there, and only if it has no uncommitted
  changes to tracked files (git also refuses to overwrite untracked files). Otherwise the checkout is not
  touched: the commit is made and the branch moves only if nobody moved it in the meantime.
- If the branches conflict, nothing changes, and the files are listed. Merge your branch into the team's branch
  in its integration session (**Open the team's branch**), resolve the conflicts there, then merge again.
- A team that is not **Done** (QA did not pass, or tasks did not finish) is merged only with **force**
  (the checkbox in the dialog).

### From the command line

```sh
virelo team new PROJECT "Items feature" --goal "Add an items list: API and page" --qa-command "pytest -q" --wait
virelo team new PROJECT "Items" --goal "…" --no-start          # plan only; read it with `team show`
virelo team plan TEAM plan.json                                # replace the plan before it starts
virelo team start TEAM --wait
virelo team list PROJECT
virelo team show TEAM
virelo team watch TEAM                                         # exits 1 unless the team is done
virelo team retry TEAM api -i "Use SQLite, not Postgres."
virelo team approve TEAM ui
virelo team qa TEAM
virelo team new PROJECT "Items" --goal "…" --model reviewer=local --model backend=MODEL_ID
virelo team models TEAM frontend=MODEL_ID planner=default
virelo team merge TEAM                                         # into the branch it started from
virelo team merge TEAM --into release --squash -m "Items feature"
virelo team cancel TEAM
virelo team delete TEAM
```

`--tasks plan.json` gives the tasks yourself. Python: `client.coding.create_team(...)`, `team(...)`,
`wait_team(...)`, `retry_task(...)`, `approve_task(...)`, `set_team_models(...)`, `merge_team(...)`
([SDK.md](SDK.md)).

## The plan

A plan has 1 to 8 tasks:

```json
[
  {"key": "api", "role": "backend", "title": "Items API",
   "instructions": "Add GET and POST /items, stored in SQLite.",
   "acceptance": "tests/test_items.py passes",
   "owns": ["app/", "tests/test_items.py"]},
  {"key": "ui", "role": "frontend", "title": "Items page",
   "instructions": "List items and add new ones with the API.",
   "owns": ["web/"], "depends_on": ["api"]}
]
```

| Field | Meaning |
| --- | --- |
| `key` | Short id: lowercase letters, digits and dashes |
| `role` | `backend`, `frontend`, `database`, `testing`, `security`, `docs`, `devops` or `general`. Tells the agent what kind of work it does. All roles have the same tools |
| `instructions`, `acceptance` | What to do, and how to tell it is done |
| `owns` | The files the task may create, change or delete, as path patterns from the project root |
| `depends_on` | Tasks that must be merged before this one starts. It then starts from the team's branch with their work in it, and is told their summaries |

**Patterns:**

- `*` and `?` match within one directory.
- `**` matches any number of directories.
- A trailing `/` means everything below that directory.

Examples: `app/`, `app/**/*.py`, `tests/test_items.py`, `**/*.css`. The `.git` directory cannot be owned.

Without a plan, a **planner** model reads the goal and the project's file list and writes one. A plan that
cannot run is refused (unknown keys or roles, dependency cycles, bad patterns). A plan that may cause conflicts
gets **warnings**: two tasks owning the same file or pattern, or one task owning everything. The warnings are
shown with the team.

## What happens to a task

```
pending ──▶ running ──▶ reviewing ──▶ approved ──▶ merged
   │           │  ▲          │            │
   │           │  └──────────┘            └──▶ merging ──▶ merged
   │           │  (fix: files it does not      (conflict: the integration agent merges)
   │           │   own, or review notes)
   ▼           ▼
blocked      failed
```

- **Running.** The agent gets the goal, its task, the files it owns, the other tasks and who owns what, and the
  summaries of the tasks it waited for. It works and commits on its branch. Anything left uncommitted is
  committed for it when its turn ends.
- **Ownership.** The files changed on its branch since it started are compared with what it owns. If it changed
  others, it is asked to put them back, up to 2 times. After that Virelo puts them back itself, in a commit on
  the task's branch: files that existed get their old content again, and new files are removed. The task shows
  which files, and the rest of its work goes on to review. If they cannot be put back, the task fails.
- **No changes.** If its branch has no changes, the agent is told so once (code shown only in its answer is not
  applied) and asked to make them with its tools. If it still changes nothing, the task is merged as a task that
  needed no change, without review.
- **What the summary claims.** If the agent's summary names files it owns that its branch does not change, or
  names in backticks (`add`, `def parse(...)`) that none of its added lines contain, it is shown those files as
  they are on its branch and asked once to make the changes. Models sometimes describe work a failed tool call
  never did. This uses one of the 2 fix rounds; a long diff (cut short) is checked for files only.
- **Review.** A reviewer model reads the task and the diff (up to 40,000 characters) and approves it or writes
  notes. With notes, the agent is asked to fix its work, up to 2 times, and is shown the files it changed as
  they are on its branch. After that the task fails, and you can
  approve it anyway. A task that changed nothing is merged without review.
- **A failed turn.** A turn that failed or was stopped is continued once, then the task fails.
- **Merge.** Approved tasks are merged into the team's branch in plan order, with a merge commit each. Before
  merging, `git merge-tree` checks for conflicts without touching any files.
  - If there are none, Virelo merges the branch itself.
  - If there are conflicts, the **integration agent** merges them in the team's own session, told to keep both
    sides. The merge counts only if the task's branch is then part of the team's branch and nothing is left
    uncommitted. Otherwise the merge is undone and the task fails, with the agent's explanation.
- **Blocked.** A task waiting for a task that failed or was cancelled is blocked. Retrying or approving that
  task unblocks it.

Merges wait while the team's own session has uncommitted changes, for example when you are editing it. They
go on once you commit or discard those changes.

## QA

When every task is merged, the **QA agent** works in the team's session. It reads the goal and the tasks'
summaries, runs the tests, and may fix small problems where the parts join, such as imports or wiring. It must
end with `QA: PASS` or `QA: FAIL`. Then:

- what it changed is committed;
- your QA command, if you gave one, runs on the team's branch under the project's command policy, for up to
  15 minutes.

The team is **done** when the agent said PASS and the command exited 0. Otherwise the QA agent gets one
**fix round**: it is told what failed (the end of the command's output, or its own FAIL report) and asked to fix
it, commit, and end with `QA: PASS` or `QA: FAIL` again. Then the command runs again. A command that the
project's policy refused gets no fix round. When the QA agent's run stopped before it gave a verdict (an
error or a limit) and the command passed, nothing is known to be broken, so the round asks it to check again
rather than to fix. When a fix round breaks a command that passed before it, its commits are undone: the
branch goes back to where the command passed (audited as `coding.team.qa.undo`), and the command runs again
there. If QA still does not pass, the team **needs attention**, and its
window shows the agent's report, the command's output, and the report from before the fix round.

## Limits and costs

| Limit | Value |
| --- | --- |
| Tasks per team | 8 |
| Agents at work at once | 1 to 4 per team (default 2) |
| Teams at work per project | 2 (planning or running) |
| New teams per user | 20 per hour (starting and re-running QA count too) |
| Fix rounds per task | 2 (ownership and review together); 1 continuation after a failed turn |
| Attempts per task | 1 to 3 (default 1); each is an agent at work and a session |
| QA fix rounds | 1 |
| A team's job | up to 24 hours |

- **Your concurrent-run allowance applies.** Each agent's turn is an ordinary chat run as you. With the default
  allowance of 3 runs at once, a team with 4 agents still runs 3 at a time, and your own chats count too. A turn
  that cannot start waits and is tried again. The daily token allowance also applies, and a team pauses when
  you reach it.
- Each task, and the team itself, is a coding session. They count towards the project's 20 active sessions.
  Retrying a task makes a new session and keeps the old one. Archive the old ones you no longer need.
- All of the team's agents share the project's sandbox and its CPU, memory and disk limits.
- Planning, review and QA use the chat model too, unless you chose other models for them.
- A team's job counts as one running job until the team stops.

## Roles

| Role | Can |
| --- | --- |
| Viewer | List teams and read them: tasks, summaries, notes, the QA report, and the sessions. |
| Editor, admin, owner | Everything: create, change the plan, start, cancel, retry, approve, re-run QA, delete. |

A team works with the rights of the person who started it, checked at every step. If that person loses access
to the workspace, or can no longer change the project, the team stops with an error. A team that is started
again (**Start**, **Carry on**, **Run QA again**, or a retry or approval while it is stopped) works as the person
who started it again.

## API

All routes are under `/api`. Each one accepts the session cookie or an API key (`Authorization: Bearer vk_…`).
Models-only keys are refused.

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/code/projects/{id}/teams` | `{title, goal, base_branch?, tasks?, max_parallel?, review?, qa_command?, models?, start?}`. A task may have `attempts` (1-3). `models`: role (or `planner`, `reviewer`, `integration`) to `local` or an external model id. Returns `201` and the team with its tasks. Without `tasks`, it is planned first. `409` with 2 teams at work, an unusable model, or external models before you confirmed (`external_ai_ack_required`) |
| GET | `/code/projects/{id}/teams?limit=` | Teams with `task_counts`, without tasks |
| GET, DELETE | `/code/teams/{id}` | GET adds `tasks` (each with `latest_run` and `branch`) and `integration_run`. DELETE: `409` while it is at work |
| PUT | `/code/teams/{id}/tasks` | `{tasks}`. Only before it starts (planned, or failed while planning) |
| POST | `/code/teams/{id}/start` | A planned team, or one that needs attention or failed |
| POST | `/code/teams/{id}/cancel` | Stops the job and the agents' turns, and cancels unfinished tasks. Returns the team and `stopped_turns` |
| POST | `/code/teams/{id}/qa` | Clears the QA report and runs QA again; every task must be merged |
| POST | `/code/teams/{id}/tasks/{key}/retry` | `{instructions?, start?}`. Failed, blocked or cancelled tasks |
| POST | `/code/teams/{id}/tasks/{key}/approve` | `{start?}`. Failed tasks whose agent worked in a session |
| PUT | `/code/teams/{id}/models` | `{models}` (`default` clears a role). Not while it is at work |
| POST | `/code/teams/{id}/merge` | `{into?, strategy? ("merge" or "squash"), message?, force?}`. `409` with `code`: `not_done` (use `force`), `conflict` (and the files), `dirty` (uncommitted changes in the checkout), `merged`. Returns the team with `merge`: `into`, `strategy`, `commit`, `team_commit`, `by`, `at`, `forced` |

Team `status`: `planning`, `planned`, `running`, `needs_attention`, `done`, `failed` or `cancelled`.

Task `status`: `pending`, `running`, `reviewing`, `approved`, `merging`, `merged`, `blocked`, `failed` or
`cancelled`.

Audited actions:

- `coding.team.create`, `plan`, `start`, `cancel`, `qa.rerun`, `task.retry`, `task.approve`, `models`,
  `merge_into` (asked) and `merged` (`into`, `strategy`, `commit`), `delete`;
- `coding.team.attempt.chosen` (`task`, `attempt`, `of`);
- `coding.team.merge` (`task`, `commit`, and `resolved_by` when the integration agent merged), `conflict`
  (`task`, `files`), `restore` (`task`, `files` put back), `qa` (`passed`, `commit`, and `fixing` when it
  goes to a fix round), `qa.undo` (`commit` the branch went back to);
- the sessions it creates are audited as `coding.session.create` with `team`.

## How it works

- **The job.** A team runs as one durable `coding.team` job on the `cpu-default` queue.
  - It plans first when the team has no tasks.
  - Then it calls the engine (`services/coding_team_engine.py`) every 8 seconds until the team stops.
  - Each step reads the team and its tasks from the database, moves each one on, and writes every change as it
    happens. A restarted worker or a retried job therefore repeats at most the step that was under way.
  - A merge that already happened is seen as merged.
  - A session that was created but not recorded is found again by its branch.
  - Starting a team again makes a new job, and an older job that is still ending hands over to it. The team
    records its job's id.
- **The agents.** Each agent's turn is a chat run in its session's conversation, started as the team's creator.
  It is a durable Temporal workflow with the coder agent's tools, working in the session's worktree. Planner and
  reviewer are structured-output calls to the chat model. Everything they read from the project (file names,
  diffs, summaries) is fenced and marked as data, not instructions.
- **Git.** All git work runs in the project's sandbox:
  - the task branches start from the team's branch;
  - `git diff --name-only <start>` lists the changed files (renames as both names, deletions included);
  - `git merge-tree --write-tree` checks for conflicts;
  - `git merge --no-ff` merges in the team's own worktree;
  - `git merge-base --is-ancestor` checks that a merge happened.
- **Data.** The tables are `code_teams` and `code_team_tasks` (migration `coding_04`), with row-level security
  like the other coding tables. Members read, and editors and above change. A team's sessions must be in the
  team's workspace (composite foreign keys).

## Not covered yet

- **Teams across projects.** A team works in one project.
- **Comparing attempts by running them.** The reviewer compares attempts from their diffs and summaries; it does
  not run each attempt's tests. Set a QA command to check the kept result.
- **Pushing.** Merging into your branch is local to the project's repository; push from the project as usual.

## Testing

- **Unit:**
  - `backend/tests/unit/test_coding_teams.py`: patterns, plan checks and warnings, ordering, prompts, the QA
    verdict, and the git helpers against real git (commit, changed files, conflicts, merge, merge abort, a dirty
    worktree, missing branches).
  - `test_coding_team_engine.py`: drives the engine step by step with real git and scripted agents. It covers
    dependencies and their order, review rounds, ownership fixes, files put back (names git would read as
    patterns too), blocked tasks, conflicts resolved and unresolved, a failed turn continued, the parallel
    limit, a dirty team worktree holding merges, QA pass and fail, the QA command, the QA fix round, a stopped QA run checked again, a breaking fix
    undone, a refused
    QA command, and losing access.
- **SDK:** `sdk/python/tests/test_teams.py` covers the client, the async client and `virelo team`.
- **RLS:** `tests/sql/rls_coding.sql` covers teams and tasks for members, viewers and other workspaces,
  including sessions of another workspace.
- **End to end:** `infrastructure/tests/e2e.sh tests/e2e/test_coding_teams.py` runs on a live stack with the
  chat model. It covers:
  - a two-task team with a dependency, reviewed, merged and QA'd, with the base branch untouched;
  - a planned team;
  - cancelling;
  - viewers and other workspaces.
