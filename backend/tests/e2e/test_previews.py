# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of background processes, ports and port forwarding (docs/PREVIEWS.md) against a running stack.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_previews.py

Covers: starting a dev server in the background (it outlives the call), its output with secret values masked,
the ports seen in the gVisor sandbox and the process behind each, an HTTP request through the forward WebSocket,
a port nothing listens on, the Origin check, processes of a coding session kept apart from the project's (and
stopped when the session is archived), the command policy, viewers (read only), other workspaces (404), stopping,
and the audit records.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

import websockets

from tests.e2e.test_coding import WS_BASE, setup  # noqa: F401  (fixture)
from tests.e2e.test_m1_flow import owner_db, reset_rate_limits  # noqa: F401  (fixtures)
from virelo.config import get_settings


def start(c, pid, command, name=None, session=None):
    return c.post(
        f"/api/code/projects/{pid}/processes",
        params={"session": session} if session else None,
        json={"command": command, **({"name": name} if name else {})},
    )


def wait_port(c, pid, port, session=None, present=True, timeout=60.0) -> dict | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = c.get(f"/api/code/projects/{pid}/ports", params={"session": session} if session else None)
        assert r.status_code == 200, r.text
        found = next((e for e in r.json() if e["port"] == port), None)
        if (found is not None) == present:
            return found
        time.sleep(1)
    raise AssertionError(f"port {port} {'never opened' if present else 'still open'}")


async def forward(c, pid, port, payload: bytes, session=None, origin=None) -> tuple[bytes, str]:
    """Send payload through the forward WebSocket and collect the reply until the connection closes."""
    q = f"port={port}" + (f"&session={session}" if session else "")
    data, text = b"", ""
    async with websockets.connect(
        f"{WS_BASE}/api/code/projects/{pid}/forward?{q}",
        additional_headers={"Cookie": f"virelo_session={c.cookies['virelo_session']}"},
        origin=origin or get_settings().public_url,
        open_timeout=120,
    ) as ws:
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await ws.send(payload)
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                msg = await asyncio.wait_for(ws.recv(), 10)
            except TimeoutError:
                continue
            except websockets.exceptions.ConnectionClosed:
                break
            if isinstance(msg, bytes):
                data += msg
            else:
                text += msg
    return data, text


def test_processes_ports_and_forwarding(setup):  # noqa: F811
    alice, carol, bob, pid = setup["alice"], setup["carol"], setup["bob"], setup["pid"]
    assert (
        alice.put(f"/api/code/projects/{pid}/env/API_TOKEN", json={"value": "s3cret-v4lue"}).status_code
        == 200
    )

    # A dev server started in the background keeps running after the call returns.
    r = start(alice, pid, "python3 -m http.server 8765 --bind 127.0.0.1", name="web")
    assert r.status_code == 201, r.text
    web = r.json()
    assert web["name"] == "web" and web["cwd"] == "/workspace" and len(web["id"]) == 12
    assert web["running"], web
    port = wait_port(alice, pid, 8765)
    assert port["reachable"] and port["mine"] and port["process"] == {"id": web["id"], "name": "web"}, port

    # Its output, with the project's secret values masked.
    r = start(alice, pid, 'echo "tok=$API_TOKEN"; sleep 120', name="echoer")
    assert r.status_code == 201, r.text
    echoer = r.json()["id"]
    deadline = time.time() + 30
    log = {}
    while time.time() < deadline:
        log = alice.get(f"/api/code/projects/{pid}/processes/{echoer}/log").json()
        if "tok=" in log["log"]:
            break
        time.sleep(1)
    assert "tok=****" in log["log"] and "s3cret" not in log["log"], log
    procs = alice.get(f"/api/code/projects/{pid}/processes").json()
    assert {p["id"] for p in procs} >= {web["id"], echoer}
    assert all("s3cret" not in p["command"] for p in procs)

    # Forwarding: check first (as `virelo preview` does), then one HTTP exchange over the WebSocket.
    r = alice.post(f"/api/code/projects/{pid}/forward", json={"port": 8765})
    assert r.status_code == 200 and r.json()["listening"] and r.json()["reachable"], r.text
    assert alice.post(f"/api/code/projects/{pid}/forward", json={"port": 8799}).json()["listening"] is False
    data, text = asyncio.run(forward(alice, pid, 8765, b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n"))
    assert data.startswith(b"HTTP/1.0 200") and b"Directory listing" in data, (data[:300], text)
    assert "README.md" in data.decode("utf-8", "replace")
    log = alice.get(f"/api/code/projects/{pid}/processes/{web['id']}/log").json()
    assert '"GET / HTTP/1.0" 200' in log["log"], log
    # A large reply arrives whole.
    alice.put(f"/api/code/projects/{pid}/file", json={"path": "big.txt", "content": "x" * 900_000})
    data, _ = asyncio.run(forward(alice, pid, 8765, b"GET /big.txt HTTP/1.0\r\n\r\n"))
    assert data.endswith(b"x" * 1000) and len(data.split(b"\r\n\r\n", 1)[1]) == 900_000

    # Nothing listening; another site; a viewer; another workspace.
    data, text = asyncio.run(forward(alice, pid, 8799, b"GET / HTTP/1.0\r\n\r\n"))
    assert data == b"" and "Nothing is listening on port 8799" in text, text
    data, text = asyncio.run(forward(alice, pid, 8765, b"GET /\r\n\r\n", origin="https://evil.example"))
    assert data == b"" and "Cross-site" in text
    _, text = asyncio.run(forward(carol, pid, 8765, b"GET /\r\n\r\n"))
    assert "Viewers can't open previews" in text
    assert carol.get(f"/api/code/projects/{pid}/processes").status_code == 200
    assert carol.get(f"/api/code/projects/{pid}/ports").status_code == 200
    assert start(carol, pid, "sleep 5").status_code == 403
    assert carol.post(f"/api/code/projects/{pid}/processes/{web['id']}/stop").status_code == 403
    assert carol.post(f"/api/code/projects/{pid}/forward", json={"port": 8765}).status_code == 403
    assert bob.get(f"/api/code/projects/{pid}/processes").status_code == 404
    assert bob.get(f"/api/code/projects/{pid}/ports").status_code == 404
    _, text = asyncio.run(forward(bob, pid, 8765, b"GET /\r\n\r\n"))
    assert "not found" in text.lower()
    r = alice.get(f"/api/code/projects/{pid}/processes/..%2F..%2Fetc/log")
    assert r.status_code in (404, 422), r.text

    # A coding session has its own processes; archiving it stops them.
    r = alice.post(f"/api/code/projects/{pid}/sessions", json={"title": "Preview session"})
    assert r.status_code == 201, r.text
    sid = r.json()["session"]["id"]
    r = start(alice, pid, "python3 -m http.server 8766", name="session-web", session=sid)
    assert r.status_code == 201, r.text
    sweb = r.json()
    assert sweb["cwd"] == f"/workspace/.git/virelo/worktrees/{sid}"
    port = wait_port(alice, pid, 8766, session=sid)
    assert port["mine"] and port["addresses"] in (["0.0.0.0"], ["::"]), port
    assert wait_port(alice, pid, 8766)["mine"] is False  # visible from the project, not its process
    assert sweb["id"] not in {p["id"] for p in alice.get(f"/api/code/projects/{pid}/processes").json()}
    assert web["id"] not in {
        p["id"] for p in alice.get(f"/api/code/projects/{pid}/processes", params={"session": sid}).json()
    }
    assert alice.get(f"/api/code/projects/{pid}/processes/{sweb['id']}/log").status_code == 404
    assert alice.post(f"/api/code/projects/{pid}/processes/{sweb['id']}/stop").status_code == 404
    data, _ = asyncio.run(forward(alice, pid, 8766, b"GET / HTTP/1.0\r\n\r\n", session=sid))
    assert data.startswith(b"HTTP/1.0 200"), data[:200]
    assert alice.post(f"/api/code/sessions/{sid}/archive").status_code == 200
    wait_port(alice, pid, 8766, present=False, timeout=30)
    assert alice.delete(f"/api/code/sessions/{sid}").status_code in (200, 204)

    # The command policy applies to background processes and previews.
    r = alice.patch(f"/api/code/projects/{pid}", json={"settings": {"command_policy": "off"}})
    assert r.status_code == 200, r.text
    assert start(alice, pid, "sleep 5").status_code == 403
    assert alice.post(f"/api/code/projects/{pid}/forward", json={"port": 8765}).status_code == 403
    _, text = asyncio.run(forward(alice, pid, 8765, b"GET /\r\n\r\n"))
    assert "Previews need commands" in text
    r = alice.patch(f"/api/code/projects/{pid}", json={"settings": {"command_policy": "allowlist",
                                                                    "allowed_commands": ["python3"]}})  # fmt: skip
    assert r.status_code == 200, r.text
    assert start(alice, pid, "sleep 5").status_code == 403
    r = start(alice, pid, "python3 --version", name="calc")
    assert r.status_code == 201, r.text
    calc = r.json()["id"]
    time.sleep(2)
    out = alice.get(f"/api/code/projects/{pid}/processes/{calc}/log").json()
    assert out["log"].startswith("Python 3.") and not out["process"]["running"], out
    assert out["process"]["exit_code"] == 0
    r = alice.patch(f"/api/code/projects/{pid}", json={"settings": {"command_policy": "open"}})
    assert r.status_code == 200, r.text

    # Changing the command policy restarted the sandbox: its processes ended with it, and are not mistaken for
    # whatever now has their process ids.
    old = {p["id"]: p for p in alice.get(f"/api/code/projects/{pid}/processes").json()}
    for gone in (web["id"], echoer):
        assert not old[gone]["running"] and old[gone]["exit_code"] is None and not old[gone]["stopped"], old[
            gone
        ]
    assert alice.post(f"/api/code/projects/{pid}/processes/{web['id']}/stop").json()["stopped"] is False
    wait_port(alice, pid, 8765, present=False, timeout=5)

    # Stopping ends the process and everything it started; the port closes.
    r = start(alice, pid, "sleep 600 & python3 -m http.server 8767", name="web2")
    assert r.status_code == 201, r.text
    web2 = r.json()
    wait_port(alice, pid, 8767)
    r = alice.post(f"/api/code/projects/{pid}/processes/{web2['id']}/stop")
    assert r.status_code == 200 and r.json()["stopped"] and r.json()["process"]["stopped"], r.text
    assert not r.json()["process"]["running"]
    wait_port(alice, pid, 8767, present=False, timeout=20)
    res = alice.post(
        f"/api/code/projects/{pid}/run", json={"command": "pgrep -f 'slee[p] 600' || echo none"}
    ).json()
    assert res["stdout"].strip() == "none", res

    admin = setup["admin"]
    for action in ("coding.process.start", "coding.process.stop", "coding.forward.open"):
        rows = admin.get("/api/admin/audit", params={"action": action}).json()
        items = rows["items"] if isinstance(rows, dict) else rows
        assert any(i.get("target_id") == pid for i in items), action
