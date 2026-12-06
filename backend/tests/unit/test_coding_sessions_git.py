# SPDX-License-Identifier: AGPL-3.0-or-later
"""The git side of coding sessions (services/coding_sessions.py), run with real git on a temporary repository: a
fake sandbox client runs each command locally, with /workspace mapped to the repository."""

from __future__ import annotations

import asyncio
import subprocess
import uuid
from pathlib import Path

import pytest

from virelo.services import coding_sessions as cs
from virelo.services.sandbox import SandboxError, Target

ID = {
    "GIT_AUTHOR_NAME": "T",
    "GIT_AUTHOR_EMAIL": "t@example.org",
    "GIT_COMMITTER_NAME": "T",
    "GIT_COMMITTER_EMAIL": "t@example.org",
}


class LocalSandbox:
    def __init__(self, repo: Path) -> None:
        self.repo = repo

    def _path(self, p: str) -> str:
        return str(self.repo) + p[len("/workspace") :] if p.startswith("/workspace") else p

    async def exec(self, t, argv, *, stdin=None, timeout_s=60, max_output=None, cwd=None, env=None, **_):
        argv = [self._path(a) for a in argv]
        p = subprocess.run(  # noqa: ASYNC221 - a test double; blocking is fine here
            argv,
            cwd=self._path(cwd or t.root),
            env={
                "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                "HOME": str(self.repo),
                **(env or {}),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        return {"exit_code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}

    async def git(self, t, *args, env=None, timeout_s=60):
        return await self.exec(t, ["git", *args], env=env)

    async def procs(self, t, *args, env=None, timeout_s=30):
        return {"processes": []}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", **ID},
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "ws"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "app.py").write_text("print('v1')\n")
    (r / ".gitignore").write_text("build/\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "init")
    return r


def run(coro):
    return asyncio.run(coro)


def test_session_lifecycle(repo: Path):
    sb = LocalSandbox(repo)
    main = Target(uuid.uuid4(), uuid.uuid4())
    sid = uuid.uuid4()
    base = run(cs.create_worktree(sb, main, sid, "virelo/s-1", "main"))
    assert base == git(repo, "rev-parse", "main").strip()
    wt = repo / ".git" / "virelo" / "worktrees" / str(sid)
    assert (wt / "app.py").read_text() == "print('v1')\n"
    assert git(repo, "status", "--porcelain") == ""  # the main checkout does not see the worktree
    t = cs.session_target(main, sid)

    # Edit, add an untracked file and an ignored one; a checkpoint captures the first two, not the branch.
    (wt / "app.py").write_text("print('v2')\n")
    (wt / "new.py").write_text("x = 1\n")
    (wt / "build").mkdir()
    (wt / "build" / "out.bin").write_text("ignored\n")
    cp1 = run(cs.checkpoint(sb, t, sid, "first", ID))
    assert cp1["message"] == "first" and not cp1["unchanged"]
    assert run(cs.checkpoint(sb, t, sid, "again", ID))["unchanged"]  # nothing changed since
    assert git(wt, "rev-parse", "HEAD").strip() == base
    assert "new.py" in git(wt, "status", "--porcelain")

    ch = run(cs.changes(sb, t, base, "main", ID, patch=True))
    assert {(f["status"], f["path"]) for f in ch["files"]} == {("M", "app.py"), ("A", "new.py")}
    assert ch["conflicts"] == [] and ch["commits"] == 0 and "print('v2')" in ch["patch"]

    # Commit in the session, then make a conflicting change on main: changes() reports the conflict.
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "session work")
    (repo / "app.py").write_text("print('main changed')\n")
    git(repo, "commit", "-qam", "main work")
    ch = run(cs.changes(sb, t, base, "main", ID, patch=False))
    assert ch["commits"] == 1 and ch["conflicts"] == ["app.py"] and "patch" not in ch

    # Restore the first checkpoint: branch back at base, files as they were then, as uncommitted changes.
    (wt / "app.py").write_text("print('v3')\n")
    res = run(cs.restore(sb, t, sid, cp1["id"], ID))
    assert res["saved_before"]
    assert git(wt, "rev-parse", "HEAD").strip() == base
    assert (wt / "app.py").read_text() == "print('v2')\n" and (wt / "new.py").exists()
    assert (wt / "build" / "out.bin").exists()  # ignored files are left alone
    cps = run(cs.list_checkpoints(sb, t, sid))
    assert [c["message"] for c in cps][:2] == [f"Before restoring checkpoint {cp1['id']}", "first"]
    # ...and the restore can be undone.
    run(cs.restore(sb, t, sid, res["saved_before"], ID))
    assert (wt / "app.py").read_text() == "print('v3')\n"
    assert git(wt, "log", "-1", "--format=%s").strip() == "session work"

    # Archive (checkpoint + remove the worktree) and bring it back with its uncommitted work.
    run(cs.checkpoint(sb, t, sid, "Archived", ID))
    run(cs.remove_worktree(sb, main, sid))
    assert not wt.exists() and run(cs.head(sb, t)) == {"present": False}
    run(cs.readd_worktree(sb, main, sid, "virelo/s-1"))
    assert (wt / "app.py").read_text() == "print('v3')\n"
    h = run(cs.head(sb, t))
    assert h["present"] and h["dirty"]

    # Fork: a new branch and worktree with the same files; the source is untouched.
    fid = uuid.uuid4()
    run(cs.fork_worktree(sb, main, sid, fid, "virelo/s-2", ID))
    fwt = repo / ".git" / "virelo" / "worktrees" / str(fid)
    assert (fwt / "app.py").read_text() == "print('v3')\n"
    assert git(fwt, "rev-parse", "--abbrev-ref", "HEAD").strip() == "virelo/s-2"
    assert git(fwt, "log", "-1", "--format=%s").strip() == "session work"

    # Delete: worktree, branch and checkpoints go; main is untouched.
    run(cs.delete_git(sb, main, sid, "virelo/s-1"))
    assert not wt.exists()
    assert "virelo/s-1" not in git(repo, "branch", "--list")
    assert git(repo, "for-each-ref", f"refs/virelo/checkpoints/{sid}/") == ""
    assert (repo / "app.py").read_text() == "print('main changed')\n"


def test_refusals(repo: Path):
    sb = LocalSandbox(repo)
    main = Target(uuid.uuid4(), uuid.uuid4())
    sid = uuid.uuid4()
    run(cs.create_worktree(sb, main, sid, "virelo/a", "main"))
    with pytest.raises(SandboxError, match="already exists"):
        run(cs.create_worktree(sb, main, uuid.uuid4(), "virelo/a", "main"))
    with pytest.raises(SandboxError, match="no commit on 'nope'"):
        run(cs.create_worktree(sb, main, uuid.uuid4(), "virelo/b", "nope"))
    with pytest.raises(SandboxError, match="Invalid branch"):
        run(cs.create_worktree(sb, main, uuid.uuid4(), "-x", "main"))
    t = cs.session_target(main, sid)
    with pytest.raises(SandboxError, match="Unknown checkpoint"):
        run(cs.restore(sb, t, sid, "123456789012", ID))
    with pytest.raises(SandboxError, match="Unknown checkpoint"):
        run(cs.restore(sb, t, sid, "../../heads/main", ID))
