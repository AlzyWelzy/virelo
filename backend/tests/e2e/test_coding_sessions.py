# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of coding sessions and project variables (docs/CODING_SESSIONS.md) against a running stack.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_coding_sessions.py

Covers: a session's own worktree and branch (files, commands, git, terminal there; the project's checkout
untouched), project variables in commands and terminals with secret values masked, changes since the start and
conflicts with the base branch, checkpoints and restoring them, the agent working in the session (needs the
language model), automatic checkpoints around its turns, fork, archive and unarchive, search, viewers (read
only) and other workspaces (404), the chat routes that must not break a session, and deletion.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
import uuid

import pytest

from tests.e2e.test_coding import WS_BASE, run, setup  # noqa: F401  (fixture)
from tests.e2e.test_m1_flow import owner_db, reset_rate_limits  # noqa: F401  (fixtures)
from virelo.config import get_settings


def file(c, pid, path, session=None):
    params = {"path": path, **({"session": session} if session else {})}
    return c.get(f"/api/code/projects/{pid}/file", params=params)


def put(c, pid, path, content, session=None):
    r = c.put(
        f"/api/code/projects/{pid}/file",
        params={"session": session} if session else None,
        json={"path": path, "content": content},
    )
    assert r.status_code == 200, r.text


def srun(c, pid, sid, command):
    r = c.post(f"/api/code/projects/{pid}/run", params={"session": sid}, json={"command": command})
    assert r.status_code == 200, r.text
    return r.json()


def wait_run(c, run_id: str, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    st: dict = {}
    while time.time() < deadline:
        st = c.get(f"/api/runs/{run_id}").json()
        if st["status"] not in ("queued", "running"):
            return st
        time.sleep(3)
    raise AssertionError(f"run {run_id} did not finish: {st}")


async def terminal(c, pid: str, sid: str, send: str, expect: str) -> str:
    import websockets

    async with websockets.connect(
        f"{WS_BASE}/api/code/projects/{pid}/terminal?cols=120&rows=30&session={sid}",
        additional_headers={"Cookie": f"virelo_session={c.cookies['virelo_session']}"},
        origin=get_settings().public_url,
        open_timeout=120,
    ) as ws:
        out = ""
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await ws.send(send.encode())
        deadline = time.time() + 90
        while time.time() < deadline and expect not in out:
            try:
                msg = await asyncio.wait_for(ws.recv(), 10)
            except TimeoutError:
                continue
            except websockets.exceptions.ConnectionClosed:
                break
            out += msg.decode("utf-8", "replace") if isinstance(msg, bytes) else msg
        return out


def test_sessions(setup):  # noqa: F811
    alice, carol, bob, pid = setup["alice"], setup["carol"], setup["bob"], setup["pid"]
    main_before = file(alice, pid, "app/__init__.py").json()["content"]

    # A session: its own branch and worktree, from the checkout's current branch.
    r = alice.post(f"/api/code/projects/{pid}/sessions", json={"title": "Greeting tweaks"})
    assert r.status_code == 201, r.text
    s1 = r.json()["session"]
    sid = s1["id"]
    assert s1["branch"].startswith("virelo/greeting-tweaks-") and s1["base_branch"] == "main"
    assert s1["status"] == "active" and len(s1["base_commit"]) == 40
    got = alice.get(f"/api/code/sessions/{sid}").json()
    assert got["worktree"]["present"] and not got["worktree"]["dirty"]

    # Files, commands and git work in the worktree; the project's checkout does not change.
    put(alice, pid, "app/__init__.py", main_before.replace("Hello", "Howdy"), session=sid)
    put(alice, pid, "NOTES.md", "# Notes\n", session=sid)
    assert "Howdy" in file(alice, pid, "app/__init__.py", sid).json()["content"]
    assert file(alice, pid, "app/__init__.py").json()["content"] == main_before
    assert file(alice, pid, "NOTES.md").status_code == 404
    res = srun(alice, pid, sid, "pwd; git rev-parse --abbrev-ref HEAD")
    assert res["stdout"].split() == [f"/workspace/.git/virelo/worktrees/{sid}", s1["branch"]], res
    assert run(alice, pid, "git status --porcelain")["stdout"] == ""  # the checkout sees nothing of it
    tree = alice.get(f"/api/code/projects/{pid}/tree", params={"session": sid}).json()
    assert "NOTES.md" in {e["path"] for e in tree["entries"]}
    st = alice.get(f"/api/code/projects/{pid}/git/status", params={"session": sid}).json()
    assert st["branch"] == s1["branch"] and {f["path"] for f in st["files"]} >= {
        "app/__init__.py",
        "NOTES.md",
    }
    # A session stays on its branch.
    r = alice.post(f"/api/code/projects/{pid}/git/checkout", params={"session": sid}, json={"branch": "main"})
    assert r.status_code == 409

    # Project variables reach commands and terminals; secret values are masked in command output.
    assert (
        alice.put(f"/api/code/projects/{pid}/env/API_TOKEN", json={"value": "s3cret-v4lue"}).status_code
        == 200
    )
    r = alice.put(f"/api/code/projects/{pid}/env/GREETING", json={"value": "hello-there", "secret": False})
    assert r.status_code == 200 and "hello-there" not in r.text
    assert alice.put(f"/api/code/projects/{pid}/env/PATH", json={"value": "/tmp"}).status_code == 422
    names = alice.get(f"/api/code/projects/{pid}/env").json()
    assert {(e["name"], e["secret"]) for e in names} == {("API_TOKEN", True), ("GREETING", False)}
    assert "s3cret" not in str(names)
    res = srun(
        alice, pid, sid, 'echo "token=$API_TOKEN greeting=$GREETING"; test "$API_TOKEN" = s3cret-v4lue'
    )
    assert res["exit_code"] == 0 and "token=**** greeting=hello-there" in res["stdout"], res
    out = asyncio.run(terminal(alice, pid, sid, 'echo "$((6*7))-$GREETING"\n', "42-hello-there"))
    assert "42-hello-there" in out and f"/workspace/.git/virelo/worktrees/{sid}" in out, out

    # Changes since the session started, and a checkpoint to come back to.
    ch = alice.get(f"/api/code/sessions/{sid}/changes", params={"patch": True}).json()
    assert {(f["status"], f["path"]) for f in ch["files"]} == {("M", "app/__init__.py"), ("A", "NOTES.md")}
    assert ch["conflicts"] == [] and "Howdy" in ch["patch"]
    cp = alice.post(f"/api/code/sessions/{sid}/checkpoints", json={"message": "greeting changed"}).json()
    assert cp["message"] == "greeting changed" and not cp["unchanged"]
    put(alice, pid, "app/__init__.py", "broken = (\n", session=sid)
    r = alice.post(f"/api/code/sessions/{sid}/checkpoints/{cp['id']}/restore")
    assert r.status_code == 200, r.text
    assert "Howdy" in file(alice, pid, "app/__init__.py", sid).json()["content"]
    cps = alice.get(f"/api/code/sessions/{sid}/checkpoints").json()
    assert cps[0]["message"].startswith("Before restoring") and cps[0]["id"] == r.json()["saved_before"]

    # Commit on the session's branch; then a conflicting commit on main is reported.
    r = alice.post(f"/api/code/projects/{pid}/git/commit", params={"session": sid}, json={"message": "Howdy"})
    assert r.status_code == 200, r.text
    put(alice, pid, "app/__init__.py", main_before.replace("Hello", "Greetings"))
    assert alice.post(f"/api/code/projects/{pid}/git/commit", json={"message": "main"}).status_code == 200
    ch = alice.get(f"/api/code/sessions/{sid}/changes").json()
    assert ch["commits"] == 1 and ch["conflicts"] == ["app/__init__.py"] and "patch" not in ch
    branches = alice.get(f"/api/code/projects/{pid}/git/branches").json()
    assert s1["branch"] in branches["branches"] and branches["current"] == "main"

    # Search, viewers and other workspaces.
    assert [
        x["id"] for x in alice.get(f"/api/code/projects/{pid}/sessions", params={"q": "greeting"}).json()
    ] == [sid]
    assert alice.get(f"/api/code/projects/{pid}/sessions", params={"q": "zzz-none"}).json() == []
    assert carol.get(f"/api/code/sessions/{sid}").status_code == 200
    assert carol.get(f"/api/code/sessions/{sid}/changes").status_code == 200
    assert carol.get(f"/api/code/projects/{pid}/env").status_code == 200
    assert carol.post(f"/api/code/sessions/{sid}/messages", json={"content": "x"}).status_code == 403
    assert carol.post(f"/api/code/sessions/{sid}/archive").status_code == 403
    assert carol.put(f"/api/code/projects/{pid}/env/X", json={"value": "y"}).status_code == 403
    r = carol.post(f"/api/code/projects/{pid}/run", params={"session": sid}, json={"command": "true"})
    assert r.status_code == 403
    for path in (
        f"/api/code/sessions/{sid}",
        f"/api/code/sessions/{sid}/changes",
        f"/api/code/projects/{pid}/env",
    ):
        assert bob.get(path).status_code == 404, path
    assert (
        bob.get(f"/api/code/projects/{pid}/file", params={"path": "NOTES.md", "session": sid}).status_code
        == 404
    )
    # The session's conversation keeps its project, and is deleted with the session only.
    conv = s1["conversation_id"]
    assert alice.put(f"/api/conversations/{conv}/project", json={"project_id": None}).status_code == 409
    assert alice.delete(f"/api/conversations/{conv}").status_code == 409
    assert alice.get(f"/api/conversations/{conv}/project").json()["session"]["id"] == sid

    # Fork: same files on a new branch, with the conversation copied.
    r = alice.post(f"/api/code/sessions/{sid}/fork", json={"title": "Try another greeting"})
    assert r.status_code == 201, r.text
    s2 = r.json()
    assert s2["forked_from"] == sid and s2["branch"] != s1["branch"]
    assert "Howdy" in file(alice, pid, "app/__init__.py", s2["id"]).json()["content"]

    # Archive: the worktree goes, the branch stays; unarchive brings the files back.
    put(alice, pid, "WIP.txt", "unsaved work\n", session=sid)
    r = alice.post(f"/api/code/sessions/{sid}/archive")
    assert r.status_code == 200 and r.json()["status"] == "archived", r.text
    assert file(alice, pid, "WIP.txt", sid).status_code == 409
    assert alice.post(f"/api/code/sessions/{sid}/messages", json={"content": "x"}).status_code == 409
    assert [x["id"] for x in alice.get(f"/api/code/projects/{pid}/sessions").json()] == [s2["id"]]
    archived = alice.get(f"/api/code/projects/{pid}/sessions", params={"status": "archived"}).json()
    assert [x["id"] for x in archived] == [sid]
    r = alice.post(f"/api/code/sessions/{sid}/unarchive")
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    assert file(alice, pid, "WIP.txt", sid).json()["content"] == "unsaved work\n"

    # Sessions idle for longer than VIRELO_CODING_SESSION_IDLE_DAYS are archived by the nightly maintenance
    # (only this test's project here, as if a month had passed).
    from datetime import UTC, datetime, timedelta

    from virelo.services.coding_sessions import archive_idle

    later = datetime.now(UTC) + timedelta(days=get_settings().coding_session_idle_days + 1)
    res = asyncio.run(archive_idle(now=later, project_id=uuid.UUID(pid)))
    assert res == {"archived": 2, "failed": 0}, res
    assert alice.get(f"/api/code/sessions/{sid}").json()["status"] == "archived"
    assert alice.post(f"/api/code/sessions/{sid}/unarchive").json()["status"] == "active"
    assert file(alice, pid, "WIP.txt", sid).json()["content"] == "unsaved work\n"

    # Deleting removes the worktree, branch and conversation; keep_branch keeps the branch.
    assert alice.delete(f"/api/code/sessions/{s2['id']}", params={"keep_branch": True}).status_code == 204
    assert alice.delete(f"/api/code/sessions/{sid}").status_code == 204
    assert alice.get(f"/api/code/sessions/{sid}").status_code == 404
    assert alice.get(f"/api/conversations/{conv}").status_code == 404
    branches = alice.get(f"/api/code/projects/{pid}/git/branches").json()["branches"]
    assert s1["branch"] not in branches and s2["branch"] in branches
    assert run(alice, pid, "git worktree list | wc -l")["stdout"].strip() == "1"
    assert alice.delete(f"/api/code/projects/{pid}/env/API_TOKEN").status_code == 204
    assert alice.delete(f"/api/code/projects/{pid}/env/API_TOKEN").status_code == 404


@pytest.mark.skipif(os.environ.get("E2E_SKIP_LLM") == "1", reason="language model tests disabled")
def test_session_agent(setup):  # noqa: F811
    alice, pid = setup["alice"], setup["pid"]
    r = alice.post(
        f"/api/code/projects/{pid}/sessions",
        json={
            "title": "Agent writes a file",
            "prompt": "Create a file named AGENT.txt containing exactly the line 'made in a session', "
            "then run `cat AGENT.txt` to check it. Do not commit.",
        },
    )
    assert r.status_code == 201, r.text
    sid, run_id = r.json()["session"]["id"], r.json()["run"]["id"]
    # The turn goes on without anyone watching it; any client can come back to it.
    st = wait_run(alice, run_id)
    assert st["status"] == "succeeded", st
    f = file(alice, pid, "AGENT.txt", sid)
    assert f.status_code == 200 and "made in a session" in f.json()["content"], f.text
    assert file(alice, pid, "AGENT.txt").status_code == 404  # only in the session's worktree
    msgs = [c.get("message") for c in alice.get(f"/api/code/sessions/{sid}/checkpoints").json()]
    assert "After the agent's turn" in msgs, msgs
    got = alice.get(f"/api/code/sessions/{sid}").json()
    assert got["latest_run"]["id"] == run_id and got["worktree"]["dirty"]

    # Pause saves a checkpoint; resume continues with the conversation so far.
    r = alice.post(f"/api/code/sessions/{sid}/pause")
    assert r.status_code == 200 and r.json()["stopped"] is False
    r = alice.post(
        f"/api/code/sessions/{sid}/resume",
        json={"content": "Append the line 'second turn' to AGENT.txt. Do not commit."},
    )
    assert r.status_code == 201, r.text
    assert wait_run(alice, r.json()["run"]["id"])["status"] == "succeeded"
    assert "second turn" in file(alice, pid, "AGENT.txt", sid).json()["content"]
    assert alice.delete(f"/api/code/sessions/{sid}").status_code == 204
