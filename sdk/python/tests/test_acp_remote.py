# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo acp --remote` driven by the official Agent Client Protocol client library, against a fake Virelo API
(coding sessions, run events, changes). The bridge must only relay: sessions are the server's coding sessions,
the server's events become ACP updates, and the turn's changes on the branch are shown to the editor."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

acp = pytest.importorskip("acp")
from acp import schema  # noqa: E402

KEY = "vk_account_test"
WS = "11111111-1111-1111-1111-111111111111"
PID = "22222222-2222-2222-2222-222222222222"
PATCH = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-return a - b\n+return a + b\n"


class FakeVirelo:
    """Just enough of the Virelo API for the bridge. `script` is what the next turn streams: "ok", "hang" (waits
    for a cancel) or "fail"."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.runs: dict[str, dict[str, Any]] = {}
        self.sent: list[tuple[str, str]] = []
        self.renamed: list[str] = []
        self.cancelled: list[str] = []
        self.auth: set[str] = set()
        self.patch = ""
        self.script = "ok"
        self.cancel_event = threading.Event()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _json(self, code: int, body: Any) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self) -> Any:
                n = int(self.headers.get("content-length") or 0)
                return json.loads(self.rfile.read(n)) if n else {}

            def _auth(self) -> bool:
                outer.auth.add(self.headers.get("authorization", ""))
                if self.headers.get("authorization") != f"Bearer {KEY}":
                    self._json(401, {"detail": "Not authenticated"})
                    return False
                return True

            def do_GET(self) -> None:
                if not self._auth():
                    return
                path = urlparse(self.path).path
                if path == "/api/workspaces":
                    return self._json(200, [{"id": WS, "name": "Main", "role": "owner"}])
                if path == f"/api/workspaces/{WS}/code/projects":
                    return self._json(200, [
                        {"id": PID, "name": "shop", "status": "ready", "github_repo": "acme/shop"},
                        {"id": "p-other", "name": "other", "status": "ready"},
                    ])  # fmt: skip
                if path == f"/api/code/projects/{PID}/sessions":
                    return self._json(200, list(outer.sessions.values()))
                if path.startswith("/api/code/sessions/") and path.endswith("/changes"):
                    return self._json(200, {"files": [], "patch": outer.patch})
                if path.startswith("/api/code/sessions/"):
                    s = outer.sessions.get(path.rsplit("/", 1)[1])
                    return self._json(200, s) if s else self._json(404, {"detail": "Session not found"})
                if path.startswith("/api/conversations/"):
                    cid = path.rsplit("/", 1)[1]
                    return self._json(200, {"id": cid, "title": "t", "messages": outer.messages.get(cid, []),
                                            "active_runs": []})  # fmt: skip
                if path.startswith("/api/runs/") and path.endswith("/events"):
                    return self._events(path.split("/")[3])
                if path.startswith("/api/runs/"):
                    return self._json(200, outer.runs[path.rsplit("/", 1)[1]])
                self._json(404, {"detail": f"no route {path}"})

            def do_POST(self) -> None:
                if not self._auth():
                    return
                path, body = urlparse(self.path).path, self._body()
                if path == f"/api/code/projects/{PID}/sessions":
                    sid = f"33333333-3333-3333-3333-{len(outer.sessions):012d}"
                    s = {"id": sid, "workspace_id": WS, "project_id": PID, "conversation_id": f"conv-{sid}",
                         "title": body["title"], "branch": f"virelo/s-{sid[-4:]}", "status": "active",
                         "updated_at": "2026-12-06T10:00:00+00:00", "latest_run": None}  # fmt: skip
                    outer.sessions[sid] = s
                    return self._json(201, {"session": s, "run": None})
                if path.endswith("/messages"):
                    sid = path.split("/")[4]
                    outer.sent.append((sid, body["content"]))
                    rid = f"run-{len(outer.runs) + 1}"
                    run = {"id": rid, "conversation_id": outer.sessions[sid]["conversation_id"], "status": "running"}
                    outer.runs[rid] = run
                    outer.sessions[sid]["latest_run"] = run
                    outer.cancel_event.clear()
                    msg = {"id": "m", "role": "user", "content": body["content"]}
                    return self._json(201, {"message": msg, "run": run})
                if path.endswith("/cancel"):
                    outer.cancelled.append(path.split("/")[4])
                    outer.cancel_event.set()
                    return self._json(200, {"stopped": True})
                self._json(404, {"detail": f"no route {path}"})

            def do_PATCH(self) -> None:
                if not self._auth():
                    return
                sid = urlparse(self.path).path.rsplit("/", 1)[1]
                outer.sessions[sid]["title"] = self._body()["title"]
                outer.renamed.append(outer.sessions[sid]["title"])
                self._json(200, outer.sessions[sid])

            def _events(self, rid: str) -> None:
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                n = 0

                def ev(data: dict[str, Any]) -> None:
                    nonlocal n
                    n += 1
                    self.wfile.write(f"id: {n}\ndata: {json.dumps(data)}\n\n".encode())
                    self.wfile.flush()

                run = outer.runs[rid]
                if outer.script == "hang":
                    ev({"type": "text", "delta": "Working"})
                    outer.cancel_event.wait(20)
                    run["status"] = "cancelled"
                elif outer.script == "fail":
                    run.update(status="failed", error="the model server is down")
                else:
                    ev({"type": "thinking", "delta": "Let me ask the coder."})
                    ev({"type": "tool_call", "id": "c1", "name": "delegate",
                        "args": {"specialist": "coder", "task": "Fix add() in app.py"}})  # fmt: skip
                    outer.patch = PATCH  # the coder changed app.py on the branch
                    ev({"type": "tool_result", "id": "c1", "name": "delegate", "content": "Fixed and tested."})
                    ev({"type": "tool_call", "id": "c2", "name": "read_file", "args": {"path": "app.py"}})
                    ev({"type": "tool_result", "id": "c2", "name": "read_file", "content": "return a + b"})
                    ev({"type": "text", "delta": "Fixed the "})
                    ev({"type": "text", "delta": "sign."})
                    run["status"] = "succeeded"
                ev({"type": "done", "run": run})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


class Editor:
    def __init__(self) -> None:
        self.updates: list[Any] = []

    async def request_permission(self, *a: Any, **kw: Any) -> Any:
        raise AssertionError("the remote agent never asks the editor for permission")

    async def session_update(self, session_id: str, update: Any, **kw: Any) -> None:
        self.updates.append(update)

    def of(self, kind: str) -> list[Any]:
        return [u for u in self.updates if u.session_update == kind]

    def text(self) -> str:
        return "".join(u.content.text for u in self.of("agent_message_chunk"))


@pytest.fixture
def api():
    f = FakeVirelo()
    yield f
    f.server.shutdown()


def start(api: FakeVirelo, tmp_path: Path, editor: Editor, *args: str, key: str = KEY):
    env = {"VIRELO_BASE_URL": api.url, "VIRELO_API_KEY": key, "VIRELO_CONFIG": str(tmp_path / "cfg.json"),
           "PATH": "/usr/bin:/bin", "PYTHONUNBUFFERED": "1"}  # fmt: skip
    argv = ["-m", "virelo.cli", "acp", "--remote", *args]
    return acp.spawn_agent_process(lambda _a: editor, sys.executable, *argv, env=env)


def text(t: str) -> schema.TextContentBlock:
    return schema.TextContentBlock(type="text", text=t)


CAPS = schema.ClientCapabilities()


async def test_a_turn_runs_on_the_server(api: FakeVirelo, tmp_path: Path):
    folder = tmp_path / "shop"  # named like the project
    folder.mkdir()
    editor = Editor()
    async with start(api, tmp_path, editor) as (conn, _proc):
        zed = schema.Implementation(name="zed", title="Zed", version="1")
        init = await conn.initialize(protocol_version=1, client_capabilities=CAPS, client_info=zed)
        caps = init.agent_capabilities
        assert init.protocol_version == 1 and caps.load_session is True
        sc = caps.session_capabilities
        assert sc.list is not None and sc.resume is not None and sc.close is not None
        s = await conn.new_session(cwd=str(folder), mcp_servers=[])
        assert api.sessions[s.session_id]["title"] == "Editor session (Zed)"
        r = await conn.prompt(session_id=s.session_id, prompt=[text("Fix the sign in add()\nIt subtracts.")])
    assert r.stop_reason == "end_turn"
    assert api.sent == [(s.session_id, "Fix the sign in add()\nIt subtracts.")]
    assert api.auth == {f"Bearer {KEY}"}
    assert api.renamed == ["Fix the sign in add()"] and editor.of("session_info_update")[0].title == api.renamed[0]
    assert editor.of("agent_thought_chunk")[0].content.text == "Let me ask the coder."
    assert editor.text() == "Fixed the sign."
    plans = editor.of("plan")  # delegations are the plan
    assert [(e.content, e.status) for e in plans[0].entries] == [("coder: Fix add() in app.py", "in_progress")]
    assert plans[-1].entries[0].status == "completed"
    calls = {u.tool_call_id: u for u in editor.of("tool_call")}
    assert calls["c1"].kind == "think" and calls["c2"].kind == "read"
    assert calls["c2"].locations[0].path == str(folder / "app.py")
    done = {u.tool_call_id: u for u in editor.of("tool_call_update")}
    assert done["c1"].status == "completed" and done["c1"].content[0].content.text == "Fixed and tested."
    changes = calls["changes-run-1"]  # what the turn changed on the branch, as one edit
    assert changes.kind == "edit" and changes.status == "completed"
    assert [x.path for x in changes.locations] == [str(folder / "app.py")]
    assert "+return a + b" in changes.content[0].content.text and "not in your local files" in changes.title


async def test_list_load_resume_close(api: FakeVirelo, tmp_path: Path):
    folder = tmp_path / "checkout"
    folder.mkdir()
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", "git@github.com:Acme/shop.git"], check=True)
    editor = Editor()
    async with start(api, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1, client_capabilities=CAPS)
        s = await conn.new_session(cwd=str(folder), mcp_servers=[])  # found by its git remote
        await conn.prompt(session_id=s.session_id, prompt=[text("Fix it")])
        conv = api.sessions[s.session_id]["conversation_id"]
        api.messages[conv] = [
            {"id": "1", "role": "user", "content": "Fix it"},
            {"id": "2", "role": "assistant", "content": "Fixed the sign.",
             "parts": [{"type": "thinking", "content": "hm"},
                       {"type": "tool_call", "id": "c1", "name": "delegate", "args": {"specialist": "coder"}}]},
        ]  # fmt: skip
        listed = await conn.list_sessions(cwd=str(folder))
        assert [(x.session_id, x.title, x.cwd) for x in listed.sessions] == [(s.session_id, "Fix it", str(folder))]
        await conn.close_session(session_id=s.session_id)

    editor = Editor()  # a new editor process picks the session up again
    async with start(api, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1, client_capabilities=CAPS)
        await conn.load_session(session_id=s.session_id, cwd=str(folder), mcp_servers=[])
        assert editor.of("user_message_chunk")[0].content.text == "Fix it"
        assert editor.text() == "Fixed the sign." and editor.of("tool_call")[0].status == "completed"
        n = len(editor.updates)
        await conn.resume_session(session_id=s.session_id, cwd=str(folder))
        assert len(editor.updates) == n  # resume does not replay
        r = await conn.prompt(session_id=s.session_id, prompt=[text("And add a test")])
        assert r.stop_reason == "end_turn" and api.sent[-1] == (s.session_id, "And add a test")
        assert api.sessions[s.session_id]["title"] == "Fix it"  # named once


async def test_cancel_and_failures(api: FakeVirelo, tmp_path: Path):
    folder = tmp_path / "anything"
    folder.mkdir()
    editor = Editor()
    async with start(api, tmp_path, editor, "--project", "shop") as (conn, _proc):
        await conn.initialize(protocol_version=1, client_capabilities=CAPS)
        mcp = schema.McpServerStdio(name="files", command="mcp-files", args=[], env=[])
        s = await conn.new_session(cwd=str(folder), mcp_servers=[mcp])
        api.script = "hang"
        turn = asyncio.ensure_future(conn.prompt(session_id=s.session_id, prompt=[text("Count to a million")]))
        for _ in range(100):
            if "Working" in editor.text():
                break
            await asyncio.sleep(0.05)
        await conn.cancel(session_id=s.session_id)
        r = await asyncio.wait_for(turn, 15)
        assert r.stop_reason == "cancelled" and api.cancelled == [s.session_id]
        assert "MCP servers (files) are not used" in editor.text()
        api.script = "fail"
        with pytest.raises(acp.RequestError) as e:
            await conn.prompt(session_id=s.session_id, prompt=[text("again")])
        assert "failed on the server: the model server is down" in str(e.value)


async def test_project_not_found_and_not_signed_in(api: FakeVirelo, tmp_path: Path):
    folder = tmp_path / "unknown"
    folder.mkdir()
    async with start(api, tmp_path, Editor()) as (conn, _proc):
        await conn.initialize(protocol_version=1, client_capabilities=CAPS)
        with pytest.raises(acp.RequestError) as e:
            await conn.new_session(cwd=str(folder), mcp_servers=[])
        assert "--project NAME" in str(e.value)
    for key in ("vk_wrong", ""):
        t0 = time.monotonic()
        async with start(api, tmp_path, Editor(), key=key) as (conn, _proc):
            await conn.initialize(protocol_version=1, client_capabilities=CAPS)
            with pytest.raises(acp.RequestError) as e:
                await conn.new_session(cwd=str(folder), mcp_servers=[])
            assert "virelo login" in str(e.value)
        assert time.monotonic() - t0 < 20
