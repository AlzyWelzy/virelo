# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the coding platform against a running stack (sandboxd, its socket proxy, gVisor).

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_coding.py

Covers: project from a template (job), file tree/read/write, path traversal and symlink escapes, commands in
the sandbox (non-root, read-only root, no network, no Docker socket), git status/diff/commit/branch/log, trust
settings (command policy, network needs the administrator), internet only through the egress proxy (when the
administrator allows it), the terminal WebSocket (and its Origin check),
viewers being read-only, cross-workspace isolation (404 everywhere), conversation attachment, audit records,
GitHub being off by default, and deletion. `test_coder_agent` asks the chat agent to use the coder specialist
(needs the language model).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time

import pytest

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    BASE,
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from virelo.config import get_settings

WS_BASE = BASE.replace("http://", "ws://")


def wait_job(c, job_id: str, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    j: dict = {}
    while time.time() < deadline:
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(2)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def admin_client(db):
    import pyotp

    email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def run(c, pid: str, command: str, timeout_s: int = 60) -> dict:
    r = c.post(f"/api/code/projects/{pid}/run", json={"command": command, "timeout_s": timeout_s})
    assert r.status_code == 200, r.text
    return r.json()


async def terminal(c, pid: str, send: str, expect: str, origin: str | None = None) -> str:
    import websockets

    headers = {"Cookie": f"virelo_session={c.cookies['virelo_session']}"}
    async with websockets.connect(
        f"{WS_BASE}/api/code/projects/{pid}/terminal?cols=120&rows=30",
        additional_headers=headers,
        origin=origin or get_settings().public_url,
        open_timeout=120,
    ) as ws:
        out = ""
        # A refused connection is accepted, sent one error message and closed: keep reading after a failed
        # send so the error is still collected, and stop at the close.
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await ws.send(send.encode())
        deadline = time.time() + 90
        while time.time() < deadline and expect not in out:
            try:
                msg = await asyncio.wait_for(ws.recv(), 10)
            except TimeoutError:
                continue
            except websockets.exceptions.ConnectionClosed as e:
                out += f"[closed {e.rcvd.code if e.rcvd else ''}]"
                break
            out += msg.decode("utf-8", "replace") if isinstance(msg, bytes) else msg
            if isinstance(msg, str) and '"type": "error"' in msg:
                break
        return out


@pytest.fixture(scope="module")
def setup(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    c_email, carol = signup_and_activate(owner_db, admin, "carol")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = alice.post(f"/api/workspaces/{ws}/members", json={"email": c_email, "role": "viewer"})
    assert r.status_code == 201, r.text
    r = alice.post(
        f"/api/workspaces/{ws}/code/projects",
        json={"name": "demo", "source": {"type": "template", "template": "python"}},
    )
    assert r.status_code == 201, r.text
    proj = r.json()
    assert proj["status"] == "creating" and proj["settings"]["network"] is False
    job = wait_job(alice, proj["job"]["id"])
    assert job["status"] == "succeeded", job
    proj = alice.get(f"/api/code/projects/{proj['id']}").json()
    assert proj["status"] == "ready" and proj["default_branch"] == "main", proj
    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "ws": ws,
        "bob_ws": bob_ws,
        "pid": proj["id"],
    }


def test_files_and_traversal(setup):
    alice, pid = setup["alice"], setup["pid"]
    tree = alice.get(f"/api/code/projects/{pid}/tree").json()
    paths = {e["path"] for e in tree["entries"]}
    assert {"app/__init__.py", "tests/test_app.py", "README.md", ".git"} <= paths, paths
    f = alice.get(f"/api/code/projects/{pid}/file", params={"path": "app/__init__.py"}).json()
    assert "def greet" in f["content"] and len(f["sha256"]) == 64
    new = f["content"].replace("Hello, {name}!", "Hello, {name}!!")
    r = alice.put(
        f"/api/code/projects/{pid}/file",
        json={"path": "app/__init__.py", "content": new, "expect_sha256": f["sha256"]},
    )
    assert r.status_code == 200, r.text
    # A stale checksum is a conflict, not a silent overwrite.
    r = alice.put(
        f"/api/code/projects/{pid}/file",
        json={"path": "app/__init__.py", "content": "x", "expect_sha256": f["sha256"]},
    )
    assert r.status_code == 409, r.text
    for bad in ("../../etc/passwd", "/workspace/../etc/passwd", "a/../../x"):
        r = alice.get(f"/api/code/projects/{pid}/file", params={"path": bad})
        assert r.status_code == 400, (bad, r.text)
        r = alice.put(f"/api/code/projects/{pid}/file", json={"path": bad, "content": "x"})
        assert r.status_code == 400, (bad, r.text)
    r = alice.put(f"/api/code/projects/{pid}/file", json={"path": ".git/config", "content": "x"})
    assert r.status_code == 400, r.text
    # A symbolic link to a file outside the project cannot be read or written through the file API.
    run(alice, pid, "ln -s /etc/passwd leak && ln -s / rootlink")
    assert alice.get(f"/api/code/projects/{pid}/file", params={"path": "leak"}).status_code == 400
    assert (
        alice.get(f"/api/code/projects/{pid}/file", params={"path": "rootlink/etc/hostname"}).status_code
        == 400
    )
    r = alice.put(f"/api/code/projects/{pid}/file", json={"path": "rootlink/tmp/x", "content": "x"})
    assert r.status_code == 400, r.text
    # The links themselves can be deleted (only the link is removed, never what it points to).
    for link in ("leak", "rootlink"):
        r = alice.delete(f"/api/code/projects/{pid}/file", params={"path": link})
        assert r.status_code == 200 and r.json()["deleted"], r.text
    assert run(alice, pid, "test -e /etc/passwd && echo kept")["stdout"].strip() == "kept"
    hits = alice.post(f"/api/code/projects/{pid}/search", json={"query": "def greet"}).json()
    assert any(h["path"] == "app/__init__.py" for h in hits["results"])


def test_sandbox_isolation(setup):
    alice, pid = setup["alice"], setup["pid"]
    out = run(
        alice,
        pid,
        "id -u; uname -r; touch /etc/x 2>&1; ls -l /var/run/docker.sock /run/docker.sock 2>&1; "
        "grep -E '^(CapEff|NoNewPrivs)' /proc/self/status; "
        "python3 -c \"import socket\ntry:\n socket.create_connection(('1.1.1.1', 53), 3); print('NET-OPEN')\n"
        "except OSError as e:\n print('NET-BLOCKED', e)\"",
    )
    text = out["stdout"] + out["stderr"]
    assert text.splitlines()[0] == "10001", text
    # A non-root user is refused by permissions first; the root filesystem is also mounted read-only.
    assert "Read-only file system" in text or "Permission denied" in text, text
    assert "No such file" in text and "NET-BLOCKED" in text and "NET-OPEN" not in text
    assert "CapEff:\t0000000000000000" in text and "NoNewPrivs:\t1" in text
    # Tests run offline in the sandbox.
    res = run(alice, pid, "python3 -m pytest -q")
    assert res["exit_code"] == 1 and "Hello, Virelo!!" in res["stdout"], res  # the edit above broke the test
    # Timeouts are enforced.
    res = run(alice, pid, "sleep 30", timeout_s=2)
    assert res["timed_out"] and res["exit_code"] != 0, res


def test_git_flow(setup):
    alice, pid = setup["alice"], setup["pid"]
    st = alice.get(f"/api/code/projects/{pid}/git/status").json()
    assert st["is_repo"] and st["branch"] == "main"
    assert any(f["path"] == "app/__init__.py" and f["worktree"] == "M" for f in st["files"]), st
    d = alice.get(f"/api/code/projects/{pid}/git/diff").json()
    assert '+    return f"Hello, {name}!!"' in d["diff"], d
    head = alice.get(f"/api/code/projects/{pid}/git/show", params={"path": "app/__init__.py"}).json()
    assert head["exists"] and 'Hello, {name}!"' in head["content"]
    r = alice.post(f"/api/code/projects/{pid}/git/branch", json={"name": "feature/excited"})
    assert r.status_code == 200, r.text
    r = alice.post(f"/api/code/projects/{pid}/git/commit", json={"message": "Greet with more enthusiasm"})
    assert r.status_code == 200 and len(r.json()["sha"]) == 40, r.text
    assert alice.post(f"/api/code/projects/{pid}/git/commit", json={"message": "again"}).status_code == 409
    log = alice.get(f"/api/code/projects/{pid}/git/log").json()
    assert log[0]["subject"] == "Greet with more enthusiasm" and log[-1]["subject"] == "Initial commit"
    br = alice.get(f"/api/code/projects/{pid}/git/branches").json()
    assert br["current"] == "feature/excited" and "main" in br["branches"]
    for bad in ("-f", "a..b", "x y"):
        assert alice.post(f"/api/code/projects/{pid}/git/branch", json={"name": bad}).status_code == 400


def test_trust_settings(setup):
    alice, pid = setup["alice"], setup["pid"]
    cfg = alice.get("/api/code/config").json()
    r = alice.patch(
        f"/api/code/projects/{pid}",
        json={"settings": {"command_policy": "allowlist", "allowed_commands": ["ls", "pytest"]}},
    )
    assert r.status_code == 200 and r.json()["settings"]["command_policy"] == "allowlist", r.text
    assert alice.post(f"/api/code/projects/{pid}/run", json={"command": "ls"}).status_code == 200
    r = alice.post(f"/api/code/projects/{pid}/run", json={"command": "python3 -V"})
    assert r.status_code == 403 and "not an allowed command" in r.json()["detail"]
    r = alice.post(f"/api/code/projects/{pid}/run", json={"command": "ls; id"})
    assert r.status_code == 403
    out = asyncio.run(terminal(alice, pid, "echo hi\n", "never"))
    assert "only available when" in out
    r = alice.patch(f"/api/code/projects/{pid}", json={"settings": {"command_policy": "open"}})
    assert r.status_code == 200
    r = alice.patch(f"/api/code/projects/{pid}", json={"settings": {"network": True}})
    if cfg["network_allowed"]:
        assert r.status_code == 200 and r.json()["network_effective"] is True
        alice.patch(f"/api/code/projects/{pid}", json={"settings": {"network": False}})
    else:
        assert r.status_code == 400 and "administrator" in r.json()["detail"]


INTERNET_PROBE = r"""python3 - <<'EOF'
import os, socket, urllib.request
print("PROXY", os.environ.get("HTTPS_PROXY", "-"))
try:
    socket.create_connection(("1.1.1.1", 443), 3)
    print("DIRECT-CONNECTED")
except OSError:
    print("direct blocked")
print("HTTPS", urllib.request.urlopen("https://example.com/", timeout=30).status)
print("HTTP", urllib.request.urlopen("http://example.com/", timeout=30).status)
for url in ("https://192.168.1.1/", "http://169.254.169.254/", "http://postgres:5432/"):
    try:
        urllib.request.urlopen(url, timeout=15)
        print("REACHED", url)
    except Exception as e:
        print("refused", url, str(e)[:50])
EOF"""


def test_internet_only_through_the_egress_proxy(setup):
    """A project with internet access reaches public sites through the egress proxy, and nothing else."""
    alice, pid = setup["alice"], setup["pid"]
    if not alice.get("/api/code/config").json()["network_allowed"]:
        pytest.skip("VIRELO_CODING_ALLOW_NETWORK is off")
    assert alice.patch(f"/api/code/projects/{pid}", json={"settings": {"network": True}}).status_code == 200
    try:
        res = run(alice, pid, INTERNET_PROBE, timeout_s=180)
        out = res["stdout"] + res["stderr"]
        assert "PROXY http://10.253." in out, out  # the proxy on the project's own network
        assert "direct blocked" in out and "DIRECT-CONNECTED" not in out, out
        assert "HTTPS 200" in out and "HTTP 200" in out, out
        assert "REACHED" not in out and out.count("\nrefused ") + out.startswith("refused ") == 3, out
    finally:
        alice.patch(f"/api/code/projects/{pid}", json={"settings": {"network": False}})


def test_terminal(setup):
    alice, pid = setup["alice"], setup["pid"]
    out = asyncio.run(terminal(alice, pid, "echo term-$((40+2)); id -u\n", "term-42"))
    assert "term-42" in out, out
    # Cross-site WebSocket hijacking: another Origin is refused.
    out = asyncio.run(terminal(alice, pid, "echo x\n", "never", origin="https://evil.example"))
    assert "Cross-site" in out and "x\r\n" not in out


def test_viewer_is_read_only(setup):
    carol, pid = setup["carol"], setup["pid"]
    assert carol.get(f"/api/code/projects/{pid}").json()["role"] == "viewer"
    assert carol.get(f"/api/code/projects/{pid}/tree").status_code == 200
    assert carol.get(f"/api/code/projects/{pid}/file", params={"path": "README.md"}).status_code == 200
    assert carol.get(f"/api/code/projects/{pid}/git/diff").status_code == 200
    checks = [
        carol.put(f"/api/code/projects/{pid}/file", json={"path": "x.txt", "content": "x"}),
        carol.delete(f"/api/code/projects/{pid}/file", params={"path": "README.md"}),
        carol.post(f"/api/code/projects/{pid}/run", json={"command": "ls"}),
        carol.post(f"/api/code/projects/{pid}/git/commit", json={"message": "x"}),
        carol.post(f"/api/code/projects/{pid}/git/branch", json={"name": "x"}),
        carol.patch(f"/api/code/projects/{pid}", json={"settings": {"command_policy": "open"}}),
        carol.delete(f"/api/code/projects/{pid}"),
        carol.post(f"/api/workspaces/{setup['ws']}/code/projects", json={"name": "v"}),
    ]
    assert [r.status_code for r in checks] == [403] * len(checks), [r.text for r in checks]
    out = asyncio.run(terminal(carol, pid, "echo x\n", "never"))
    assert "Viewers can't open a terminal" in out


def test_cross_workspace_isolation(setup):
    bob, pid, ws = setup["bob"], setup["pid"], setup["ws"]
    assert bob.get(f"/api/workspaces/{ws}/code/projects").status_code == 404
    checks = [
        bob.get(f"/api/code/projects/{pid}"),
        bob.get(f"/api/code/projects/{pid}/tree"),
        bob.get(f"/api/code/projects/{pid}/file", params={"path": "README.md"}),
        bob.put(f"/api/code/projects/{pid}/file", json={"path": "x", "content": "x"}),
        bob.post(f"/api/code/projects/{pid}/run", json={"command": "ls"}),
        bob.get(f"/api/code/projects/{pid}/git/status"),
        bob.post(f"/api/code/projects/{pid}/git/commit", json={"message": "x"}),
        bob.get(f"/api/code/projects/{pid}/sandbox"),
        bob.post(f"/api/code/projects/{pid}/sandbox/stop"),
        bob.patch(f"/api/code/projects/{pid}", json={"name": "pwned"}),
        bob.delete(f"/api/code/projects/{pid}"),
        bob.post(f"/api/workspaces/{ws}/code/projects", json={"name": "x"}),
    ]
    assert [r.status_code for r in checks] == [404] * len(checks), [r.text for r in checks]
    # Bob cannot attach his own conversation to Alice's project.
    conv = bob.post(f"/api/workspaces/{setup['bob_ws']}/conversations", json={}).json()
    assert bob.put(f"/api/conversations/{conv['id']}/project", json={"project_id": pid}).status_code == 404
    out = asyncio.run(terminal(bob, pid, "echo x\n", "never"))
    assert "Project not found" in out
    # Bob's own project lives in a different sandbox and cannot see Alice's files.
    r = bob.post(f"/api/workspaces/{setup['bob_ws']}/code/projects", json={"name": "bobs"})
    bp = r.json()
    assert wait_job(bob, bp["job"]["id"])["status"] == "succeeded"
    res = run(bob, bp["id"], "ls / /workspace; ls /projects 2>&1; cat /proc/1/cmdline | tr '\\0' ' '")
    assert "app" not in res["stdout"].split() and "No such file" in res["stdout"] + res["stderr"]
    assert bob.delete(f"/api/code/projects/{bp['id']}").status_code == 204


def test_conversation_attach_and_audit(setup):
    alice, admin, pid, ws = setup["alice"], setup["admin"], setup["pid"], setup["ws"]
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    r = alice.put(f"/api/conversations/{conv['id']}/project", json={"project_id": pid})
    assert r.status_code == 200 and r.json()["project"]["id"] == pid
    assert alice.get(f"/api/conversations/{conv['id']}/project").json()["project"]["id"] == pid
    assert setup["carol"].put(
        f"/api/conversations/{conv['id']}/project", json={"project_id": None}
    ).status_code in (
        403,
        404,
    )
    for action in (
        "coding.project.create",
        "coding.command.run",
        "coding.file.write",
        "coding.terminal.open",
    ):
        rows = admin.get("/api/admin/audit", params={"action": action}).json()
        items = rows["items"] if isinstance(rows, dict) else rows
        assert any(i.get("target_id") == pid for i in items), action


def test_github_is_optional(setup):
    alice = setup["alice"]
    st = alice.get("/api/code/github").json()
    assert st["connected"] is False and "token" not in json.dumps(st).replace("token_hint", "")
    if not st["enabled"]:
        r = alice.put("/api/code/github", json={"token": "ghp_" + "a" * 36})
        assert r.status_code == 400 and "switched off" in r.json()["detail"]
    else:
        r = alice.put("/api/code/github", json={"token": "ghp_" + "a" * 36})
        assert r.status_code == 400  # GitHub rejects a made-up token; nothing is stored
        assert alice.get("/api/code/github").json()["connected"] is False
    token = os.environ.get("E2E_GITHUB_TOKEN")
    if st["enabled"] and token:
        r = alice.put("/api/code/github", json={"token": token})
        assert r.status_code == 200 and token not in r.text
        assert token not in alice.get("/api/code/github").text
        assert alice.delete("/api/code/github").status_code == 204


@pytest.mark.skipif(os.environ.get("E2E_SKIP_LLM") == "1", reason="language model tests disabled")
def test_coder_agent(setup):
    alice, pid, ws = setup["alice"], setup["pid"], setup["ws"]
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    alice.put(f"/api/conversations/{conv['id']}/project", json={"project_id": pid})
    r = alice.post(
        f"/api/conversations/{conv['id']}/messages",
        json={
            "content": "Delegate this to the coder specialist: create a file named NOTES.txt in the project "
            "containing exactly the line 'coder was here', then run `cat NOTES.txt` to check it."
        },
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["run"]["id"]
    deadline = time.time() + 600
    while time.time() < deadline:
        st = alice.get(f"/api/runs/{run_id}").json()
        if st["status"] not in ("queued", "running"):
            break
        time.sleep(3)
    assert st["status"] == "succeeded", st
    f = alice.get(f"/api/code/projects/{pid}/file", params={"path": "NOTES.txt"})
    assert f.status_code == 200 and "coder was here" in f.json()["content"], f.text


def test_delete_project(setup):
    alice, pid = setup["alice"], setup["pid"]
    assert alice.delete(f"/api/code/projects/{pid}").status_code == 204
    assert alice.get(f"/api/code/projects/{pid}").status_code == 404
