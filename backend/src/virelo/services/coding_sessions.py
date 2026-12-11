# SPDX-License-Identifier: AGPL-3.0-or-later
"""Git side of coding sessions (docs/CODING_SESSIONS.md), run inside the project's sandbox.

A session works in its own linked worktree, `/workspace/.git/virelo/worktrees/<session id>`, on its own branch.
The worktree sits inside the repository's `.git` directory, so neither git nor the project's file tree, search
and code index see it, and it is removed with the project. All sessions of a project share its sandbox (and its
CPU, memory and disk limits).

Checkpoints are commits under `refs/virelo/checkpoints/<session id>/<time>`: a snapshot of the worktree as it is,
uncommitted and untracked files included (ignored ones not), whose parent is the branch head at the time. They
are made from a temporary index, so the session's branch, index and files are not touched. Restoring one puts
the branch back at that parent and the files as they were, as uncommitted changes, after saving the current
state as a checkpoint of its own: a restore can always be undone.

Every value reaches the shell scripts as a positional argument, never inside the script text.
"""

from __future__ import annotations

import contextlib
import re
import uuid
from typing import Any

from virelo.services import coding_procs
from virelo.services.coding import _git_err, check_branch
from virelo.services.sandbox import SandboxClient, SandboxError, Target

WORKTREES = "/workspace/.git/virelo/worktrees"
CKPT_PREFIX = "refs/virelo/checkpoints"
CKPT_ID = re.compile(r"^[0-9]{10,25}$")
SHA = re.compile(r"^[0-9a-f]{40,64}$")
MAX_DIFF = 400_000
TIMEOUT = 120


def worktree_dir(session_id: uuid.UUID) -> str:
    return f"{WORKTREES}/{session_id}"


def session_target(main: Target, session_id: uuid.UUID) -> Target:
    return Target(main.project_id, main.workspace_id, main.network, worktree_dir(session_id))


def main_target(t: Target) -> Target:
    return Target(t.project_id, t.workspace_id, t.network)


async def _sh(
    sb: SandboxClient, t: Target, script: str, *args: str, env: dict[str, str] | None = None
) -> str:
    res = await sb.exec(
        t, ["sh", "-c", script, "sh", *args], env=env, timeout_s=TIMEOUT, max_output=2_000_000
    )
    if res.get("exit_code") != 0:
        msg = (res.get("stderr") or res.get("stdout") or "").strip()
        if "not a git repository" in msg or "No such file or directory" in msg and "cd:" in msg:
            raise SandboxError(
                "The session's worktree is missing (archived, or removed outside Virelo).",
                code="gone",
                status=409,
            )
        raise _git_err(res, "git")
    return res.get("stdout") or ""


# The snapshot of the worktree as a commit object, printed as "<commit> <tree>". $1: message. Needs an identity.
_SNAPSHOT = r"""
set -e
idx=$(mktemp)
trap 'rm -f "$idx"' EXIT
# -p: keep the index mtime, or git trusts stat data for files edited in the same second (racy git)
cp -p "$(git rev-parse --git-path index)" "$idx" 2>/dev/null || true
export GIT_INDEX_FILE="$idx"
git add -A
tree=$(git write-tree)
commit=$(git commit-tree "$tree" -p HEAD -m "$1")
echo "$commit $tree"
"""


async def create_worktree(
    sb: SandboxClient, main: Target, session_id: uuid.UUID, branch: str, base: str
) -> str:
    """Add the session's worktree on a new branch from `base` (a branch name); return the base commit."""
    check_branch(branch)
    check_branch(base)
    script = r"""
set -e
if ! git rev-parse -q --verify "$1^{commit}" >/dev/null; then
  echo "The project has no commit on '$1' yet: commit once, then start a session." >&2; exit 3
fi
if git rev-parse -q --verify "refs/heads/$2" >/dev/null; then
  echo "A branch named '$2' already exists." >&2; exit 3
fi
base=$(git rev-parse "$1^{commit}")
mkdir -p "$(dirname "$3")"
git worktree add -q -b "$2" "$3" "$base"
echo "$base"
"""
    out = await _sh(sb, main_target(main), script, base, branch, worktree_dir(session_id))
    return out.strip().splitlines()[-1]


async def checkpoint(
    sb: SandboxClient, t: Target, session_id: uuid.UUID, message: str, identity: dict[str, str]
) -> dict[str, Any]:
    """Save the worktree as a checkpoint; if nothing changed since the last one, return that one instead."""
    message = (message or "Checkpoint").strip()[:500] or "Checkpoint"
    script = (
        _SNAPSHOT
        + r"""
last=$(git for-each-ref --sort=-refname --count=1 --format='%(objectname)' "$2/")
if [ -n "$last" ] && [ "$(git rev-parse "$last^{tree}")" = "$tree" ] \
   && [ "$(git rev-parse "$last^")" = "$(git rev-parse HEAD)" ]; then
  echo "same $last"; exit 0
fi
id=$(date +%s%N)
git update-ref "$2/$id" "$commit"
echo "new $id"
"""
    )
    out = await _sh(sb, t, script, message, f"{CKPT_PREFIX}/{session_id}", env=identity)
    last = out.strip().splitlines()[-1].split()
    cps = await list_checkpoints(sb, t, session_id)
    if last[0] == "same":
        cp = next((c for c in cps if c["sha"] == last[1]), cps[0] if cps else {})
        return {**cp, "unchanged": True}
    cp = next((c for c in cps if c["id"] == last[1]), {})
    return {**cp, "unchanged": False}


async def list_checkpoints(sb: SandboxClient, t: Target, session_id: uuid.UUID) -> list[dict[str, Any]]:
    script = r"""git for-each-ref --sort=-refname --format='%(refname:lstrip=4)%09%(objectname)%09%(creatordate:iso-strict)%09%(subject)' "$1/" """
    out = await _sh(sb, main_target(t), script, f"{CKPT_PREFIX}/{session_id}")
    cps = []
    for line in out.split("\n"):
        parts = line.split("\t", 3)
        if len(parts) == 4 and CKPT_ID.fullmatch(parts[0]):
            cps.append({"id": parts[0], "sha": parts[1], "at": parts[2], "message": parts[3]})
    return cps


async def restore(
    sb: SandboxClient, t: Target, session_id: uuid.UUID, checkpoint_id: str, identity: dict[str, str]
) -> dict[str, Any]:
    """Put the worktree back as it was at a checkpoint (after saving the current state as one)."""
    if not CKPT_ID.fullmatch(checkpoint_id or ""):
        raise SandboxError("Unknown checkpoint.", code="not_found", status=404)
    ref = f"{CKPT_PREFIX}/{session_id}/{checkpoint_id}"
    probe = await sb.git(main_target(t), "rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
    if probe.get("exit_code") != 0:
        raise SandboxError("Unknown checkpoint.", code="not_found", status=404)
    before = await checkpoint(sb, t, session_id, f"Before restoring checkpoint {checkpoint_id}", identity)
    script = r"""
set -e
git reset -q --hard "$1^"
git clean -fdq
git read-tree -u --reset "$1"
git reset -q
"""
    await _sh(sb, t, script, ref)
    return {"restored": checkpoint_id, "saved_before": before.get("id")}


async def apply_checkpoint_files(sb: SandboxClient, t: Target, ref_or_sha: str) -> None:
    """Make the worktree's files those of a checkpoint (its branch head must already be the parent)."""
    await _sh(sb, t, 'set -e\ngit read-tree -u --reset "$1"\ngit reset -q\n', ref_or_sha)


async def changes(
    sb: SandboxClient, t: Target, base_commit: str, base_branch: str, identity: dict[str, str], *, patch: bool
) -> dict[str, Any]:
    """What the session changed since it started (commits and uncommitted files), and whether merging it into
    the base branch as it is now would conflict."""
    if not SHA.fullmatch(base_commit or ""):
        raise SandboxError("The session has no base commit.", code="bad_ref", status=409)
    check_branch(base_branch)
    script = (
        _SNAPSHOT.replace('echo "$commit $tree"', "")
        + r"""
printf '%s\n' "@@files"
git diff --no-color --name-status -M "$2" "$commit"
printf '%s\n' "@@stat"
git diff --no-color --shortstat "$2" "$commit"
printf '%s\n' "@@ahead"
git rev-list --count "$2..HEAD"
printf '%s\n' "@@conflicts"
if git rev-parse -q --verify "refs/heads/$3" >/dev/null; then
  git merge-tree --write-tree --name-only --no-messages "refs/heads/$3" "$commit" | tail -n +2 || true
else
  echo "@@nobase"
fi
if [ "$4" = 1 ]; then
  printf '%s\n' "@@patch"
  git diff --no-color -M "$2" "$commit"
fi
"""
    )
    out = await _sh(
        sb, t, script, "session changes", base_commit, base_branch, "1" if patch else "0", env=identity
    )
    sections: dict[str, list[str]] = {}
    current = ""
    for line in out.split("\n"):
        if line.startswith("@@") and line[2:] in ("files", "stat", "ahead", "conflicts", "patch", "nobase"):
            current = line[2:]
            sections.setdefault(current, [])
            continue
        if current:
            sections[current].append(line)
    files = []
    for line in sections.get("files", []):
        parts = line.split("\t")
        if len(parts) >= 2:
            files.append(
                {"status": parts[0][:1], "path": parts[-1], **({"from": parts[1]} if len(parts) == 3 else {})}
            )
    text = "\n".join(sections.get("patch", []))
    ahead = "".join(sections.get("ahead", [])).strip()
    return {
        "files": files,
        "summary": " ".join(x.strip() for x in sections.get("stat", []) if x.strip()),
        "commits": int(ahead) if ahead.isdigit() else 0,
        "conflicts": None
        if "nobase" in sections
        else [c for c in sections.get("conflicts", []) if c.strip()],
        **({"patch": text[:MAX_DIFF], "patch_truncated": len(text) > MAX_DIFF} if patch else {}),
    }


async def remove_worktree(sb: SandboxClient, main: Target, session_id: uuid.UUID) -> None:
    """Stop the session's background processes (docs/PREVIEWS.md), then remove its worktree."""
    with contextlib.suppress(SandboxError):  # an older sandbox image has no process helper
        await coding_procs.stop_all(sb, session_target(main, session_id))
    script = r"""
if [ -e "$1" ]; then git worktree remove --force "$1" || rm -rf "$1"; fi
git worktree prune
"""
    await _sh(sb, main_target(main), script, worktree_dir(session_id))


async def readd_worktree(sb: SandboxClient, main: Target, session_id: uuid.UUID, branch: str) -> None:
    """Recreate an archived session's worktree on its branch; bring back the files of the checkpoint taken when
    it was archived, if the branch has not moved since."""
    check_branch(branch)
    script = r"""
set -e
git worktree prune
if [ ! -e "$1" ]; then
  if ! git rev-parse -q --verify "refs/heads/$2" >/dev/null; then
    echo "The session's branch '$2' no longer exists." >&2; exit 3
  fi
  mkdir -p "$(dirname "$1")"
  git worktree add -q "$1" "$2"
fi
last=$(git for-each-ref --sort=-refname --count=1 --format='%(objectname)' "$3/")
if [ -n "$last" ] && [ "$(git rev-parse "$last^")" = "$(git rev-parse "refs/heads/$2")" ]; then
  cd "$1"
  git read-tree -u --reset "$last"
  git reset -q
fi
"""
    await _sh(sb, main_target(main), script, worktree_dir(session_id), branch, f"{CKPT_PREFIX}/{session_id}")


async def fork_worktree(
    sb: SandboxClient,
    main: Target,
    source_id: uuid.UUID,
    new_id: uuid.UUID,
    branch: str,
    identity: dict[str, str],
) -> None:
    """A new worktree on a new branch, with the source session's files as they are now (checkpointed first)."""
    check_branch(branch)
    cp = await checkpoint(sb, session_target(main, source_id), source_id, "Forked", identity)
    if not cp.get("sha"):
        raise SandboxError("Could not save the session before forking it.", status=409)
    script = r"""
set -e
if git rev-parse -q --verify "refs/heads/$2" >/dev/null; then
  echo "A branch named '$2' already exists." >&2; exit 3
fi
mkdir -p "$(dirname "$1")"
git worktree add -q -b "$2" "$1" "$3^"
cd "$1"
git read-tree -u --reset "$3"
git reset -q
"""
    await _sh(sb, main_target(main), script, worktree_dir(new_id), branch, cp["sha"])


async def delete_git(sb: SandboxClient, main: Target, session_id: uuid.UUID, branch: str) -> None:
    """Remove the worktree, the branch and the checkpoints of a session."""
    check_branch(branch)
    await remove_worktree(sb, main, session_id)
    script = r"""
git for-each-ref --format='%(refname)' "$1/" | while read -r r; do git update-ref -d "$r"; done
if git rev-parse -q --verify "refs/heads/$2" >/dev/null; then git branch -q -D "$2"; fi
true
"""
    await _sh(sb, main_target(main), script, f"{CKPT_PREFIX}/{session_id}", branch)


async def head(sb: SandboxClient, t: Target) -> dict[str, Any]:
    """The worktree's branch head and whether it has uncommitted changes (None when the worktree is missing)."""
    script = r"""
cd "$1" 2>/dev/null || { echo "@@gone"; exit 0; }
git rev-parse HEAD
git status --porcelain=v1 | head -n 1
"""
    out = await _sh(sb, main_target(t), script, t.root)
    lines = out.split("\n")
    if lines and lines[0] == "@@gone":
        return {"present": False}
    return {"present": True, "head": lines[0].strip(), "dirty": bool(len(lines) > 1 and lines[1].strip())}


async def auto_checkpoint(user_id: uuid.UUID, conversation_id: uuid.UUID | None, message: str) -> None:
    """Checkpoint the session of a conversation, if it is one, around an agent turn. Best effort: a turn never
    fails because of it (a missing worktree or a slow repository is logged and skipped)."""
    import asyncio
    import logging

    from sqlalchemy import select

    from virelo.db import db_session
    from virelo.db.models import User
    from virelo.db.models_coding import CodeProject, CodeSession
    from virelo.jobs.handlers.coding import git_identity
    from virelo.services.sandbox import target_for

    if conversation_id is None:
        return
    try:
        async with db_session(user_id) as s:
            cs = await s.scalar(select(CodeSession).where(CodeSession.conversation_id == conversation_id))
            if cs is None or cs.status != "active":
                return
            proj = await s.get(CodeProject, cs.project_id)
            user = await s.get(User, user_id)
        if proj is None or proj.status != "ready":
            return
        t = session_target(target_for(proj), cs.id)
        await asyncio.wait_for(checkpoint(SandboxClient(), t, cs.id, message, git_identity(user)), 25)
    except Exception as e:
        logging.getLogger(__name__).warning("session checkpoint skipped (%s): %s", conversation_id, e)


async def archive_idle(*, heartbeat=None, now=None, project_id: uuid.UUID | None = None) -> dict[str, int]:
    """Archive active sessions untouched for `coding_session_idle_days` (0: never) and not running a turn: a
    checkpoint keeps their uncommitted work, the worktree is removed, the branch and checkpoints stay."""
    import logging
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import func, select

    from virelo.config import get_settings
    from virelo.db import db_session
    from virelo.db.models import Run, RunStatus
    from virelo.db.models_coding import CodeProject, CodeSession
    from virelo.services.audit import audit
    from virelo.services.sandbox import target_for

    days = get_settings().coding_session_idle_days
    if days <= 0:
        return {"archived": 0, "failed": 0}
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    identity = {
        "GIT_AUTHOR_NAME": "Virelo",
        "GIT_AUTHOR_EMAIL": "virelo@localhost",
        "GIT_COMMITTER_NAME": "Virelo",
        "GIT_COMMITTER_EMAIL": "virelo@localhost",
    }
    async with db_session(is_admin=True) as s:
        busy = select(Run.conversation_id).where(
            Run.status.in_([RunStatus.queued, RunStatus.running]), Run.conversation_id.is_not(None)
        )
        rows = (
            await s.execute(
                select(CodeSession, CodeProject)
                .join(CodeProject, CodeProject.id == CodeSession.project_id)
                .where(
                    CodeSession.status == "active",
                    CodeSession.updated_at < cutoff,
                    CodeProject.status == "ready",
                    CodeSession.conversation_id.not_in(busy),
                    *([CodeSession.project_id == project_id] if project_id else []),
                )
                .limit(500)
            )
        ).all()
    done = failed = 0
    sb = SandboxClient()
    for cs, proj in rows:
        main = target_for(proj)
        t = session_target(main, cs.id)
        try:
            if (await head(sb, t)).get("present"):
                await checkpoint(sb, t, cs.id, f"Archived after {days} idle days", identity)
            await remove_worktree(sb, main, cs.id)
        except SandboxError as e:
            logging.getLogger(__name__).warning("could not archive idle session %s: %s", cs.id, e.message)
            failed += 1
            continue
        async with db_session(is_admin=True) as s:
            row = await s.get(CodeSession, cs.id)
            if row is not None and row.status == "active":
                row.status, row.archived_at = "archived", func.now()
                await audit(
                    s,
                    "coding.session.archive_idle",
                    actor=None,
                    target_type="code_session",
                    target_id=cs.id,
                    workspace_id=cs.workspace_id,
                    days=days,
                )
        done += 1
        if heartbeat:
            heartbeat(done)
    return {"archived": done, "failed": failed}
