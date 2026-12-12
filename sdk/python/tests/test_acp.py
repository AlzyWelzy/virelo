# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo acp` driven by the official Agent Client Protocol client library (agent-client-protocol, the same
schema editors use), against a scripted fake model server: the protocol messages are validated by that
library's models, and the agent's file edits, permissions, commands and cancellation are checked end to end."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

acp = pytest.importorskip("acp")
from acp import schema  # noqa: E402


class FakeModel:
    """An OpenAI-compatible /v1/chat/completions that streams the next scripted reply. A reply is a string
    (text) or a list of (name, arguments) tool calls; "hang" never answers (for cancellation)."""

    def __init__(self) -> None:
        self.script: list[Any] = []
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.requests.append(body)
                outer.headers.append({k.lower(): v for k, v in self.headers.items()})
                if self.headers.get("authorization") != "Bearer vk_test":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"error": {"message": "Invalid API key."}}')
                    return
                reply = outer.script.pop(0) if outer.script else "done"
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                if reply == "hang":
                    threading.Event().wait(30)
                    return

                def event(delta: dict[str, Any], finish: str | None = None) -> None:
                    chunk = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()

                if isinstance(reply, str):
                    event({"reasoning_content": "thinking"})
                    for part in (reply[: len(reply) // 2], reply[len(reply) // 2 :]):
                        event({"content": part})
                    event({}, "stop")
                else:
                    for i, (name, args) in enumerate(reply):
                        a = json.dumps(args)
                        event({"tool_calls": [{"index": i, "id": f"call_{len(outer.requests)}_{i}", "type": "function",
                                               "function": {"name": name, "arguments": a[:5]}}]})  # fmt: skip
                        event({"tool_calls": [{"index": i, "function": {"arguments": a[5:]}}]})
                    event({}, "tool_calls")
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


class Editor:
    """The editor side: records updates, answers permission requests, reads and writes files."""

    def __init__(self) -> None:
        self.updates: list[Any] = []
        self.permissions: list[Any] = []
        self.answer = "allow_once"
        self.writes: list[str] = []

    async def request_permission(self, session_id: str, tool_call: Any, options: list[Any], **kw: Any) -> Any:
        self.permissions.append((tool_call, [o.option_id for o in options]))
        if self.answer == "cancel":
            return schema.RequestPermissionResponse(outcome=schema.DeniedOutcome(outcome="cancelled"))
        return schema.RequestPermissionResponse(
            outcome=schema.AllowedOutcome(outcome="selected", option_id=self.answer)
        )

    async def session_update(self, session_id: str, update: Any, **kw: Any) -> None:
        self.updates.append(update)

    async def read_text_file(self, session_id: str, path: str, line: Any = None, limit: Any = None, **kw: Any) -> Any:
        return schema.ReadTextFileResponse(content=Path(path).read_text())

    async def write_text_file(self, session_id: str, path: str, content: str, **kw: Any) -> Any:
        self.writes.append(path)
        Path(path).write_text(content)
        return schema.WriteTextFileResponse()

    def kinds(self) -> list[str]:
        return [u.session_update for u in self.updates]

    def text(self) -> str:
        return "".join(u.content.text for u in self.updates if u.session_update == "agent_message_chunk")


@pytest.fixture
def model():
    m = FakeModel()
    yield m
    m.server.shutdown()


async def start(model: FakeModel, tmp_path: Path, editor: Editor, key: str = "vk_test"):
    env = {"VIRELO_BASE_URL": model.url, "VIRELO_INFERENCE_KEY": key, "VIRELO_CONFIG": str(tmp_path / "cfg.json"),
           "PATH": "/usr/bin:/bin", "PYTHONUNBUFFERED": "1"}  # fmt: skip
    return acp.spawn_agent_process(lambda _agent: editor, sys.executable, "-m", "virelo.cli", "acp", env=env)


def text(t: str) -> schema.TextContentBlock:
    return schema.TextContentBlock(type="text", text=t)


async def test_edit_with_permission_and_diff(model: FakeModel, tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "app.py").write_text("def add(a, b):\n    return a - b\n")
    (project / "AGENTS.md").write_text("Use four spaces.")
    model.script = [
        [("read_file", {"path": "app.py"})],
        [("edit_file", {"path": "app.py", "old_text": "a - b", "new_text": "a + b"})],
        "Fixed the sign.",
    ]
    editor = Editor()
    async with await start(model, tmp_path, editor) as (conn, _proc):
        caps = schema.ClientCapabilities(fs=schema.FileSystemCapabilities(read_text_file=True, write_text_file=True))
        init = await conn.initialize(protocol_version=1, client_capabilities=caps)
        assert init.protocol_version == 1 and init.agent_info.name == "virelo"
        s = await conn.new_session(cwd=str(project), mcp_servers=[])
        assert s.modes.current_mode_id == "ask"
        r = await conn.prompt(session_id=s.session_id, prompt=[text("fix add")])
    assert r.stop_reason == "end_turn"
    assert (project / "app.py").read_text() == "def add(a, b):\n    return a + b\n"
    assert editor.writes == [str((project / "app.py").resolve())]  # through the editor, not behind its back
    # one permission request, for the edit only (reading needs none), with the four standard options
    assert len(editor.permissions) == 1
    tc, opts = editor.permissions[0]
    assert tc.kind == "edit" and opts == ["allow_once", "allow_always", "reject_once", "reject_always"]
    # the request shows the change it asks about (Zed shows the tool call's content while it waits)
    shown = tc.content[0]
    assert shown.type == "diff" and shown.old_text.endswith("a - b\n") and shown.new_text.endswith("a + b\n")
    kinds = editor.kinds()
    assert "agent_thought_chunk" in kinds and editor.text() == "Fixed the sign."
    done = [u for u in editor.updates if u.session_update == "tool_call_update" and u.status == "completed"]
    diff = done[-1].content[0]
    assert diff.type == "diff" and diff.old_text.endswith("a - b\n") and diff.new_text.endswith("a + b\n")
    # The model saw the numbered file, the project instructions, and gets a session id header.
    assert "1\tdef add(a, b):" in model.requests[1]["messages"][-1]["content"]
    assert "Use four spaces." in model.requests[0]["messages"][0]["content"]
    assert model.headers[0]["x-virelo-session-id"] == s.session_id
    assert model.requests[0]["model"] == "virelo-coder" and model.requests[0]["stream"] is True


async def test_rejected_command_and_always_allow(model: FakeModel, tmp_path: Path):
    model.script = [
        [("run_command", {"command": "echo hi > made.txt"})],
        "Not run.",
        [("run_command", {"command": "echo one"})],
        [("run_command", {"command": "echo two"})],
        "Ran both.",
    ]
    editor = Editor()
    editor.answer = "reject_once"
    async with await start(model, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1)
        s = await conn.new_session(cwd=str(tmp_path), mcp_servers=[])
        r = await conn.prompt(session_id=s.session_id, prompt=[text("make a file")])
        assert r.stop_reason == "end_turn" and not (tmp_path / "made.txt").exists()
        assert model.requests[1]["messages"][-1]["content"] == "The user did not allow this action."
        editor.answer = "allow_always"
        r = await conn.prompt(session_id=s.session_id, prompt=[text("run two")])
    assert r.stop_reason == "end_turn"
    assert len(editor.permissions) == 2  # the second command was allowed by "always"
    outputs = [m["content"] for m in model.requests[-1]["messages"] if m["role"] == "tool"]
    assert outputs[-2].startswith("one") and outputs[-1].startswith("two") and "[exit code 0]" in outputs[-1]


async def test_paths_outside_the_project_are_refused(model: FakeModel, tmp_path: Path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "secret.txt").write_text("s3cret")
    model.script = [[("read_file", {"path": "../secret.txt"})], "ok"]
    editor = Editor()
    async with await start(model, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1)
        s = await conn.new_session(cwd=str(tmp_path / "proj"), mcp_servers=[])
        await conn.prompt(session_id=s.session_id, prompt=[text("read it")])
    result = model.requests[1]["messages"][-1]["content"]
    assert "outside the project folder" in result and "s3cret" not in result


async def test_search_skips_symlinks_out_of_the_project(model: FakeModel, tmp_path: Path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "secret.txt").write_text("token=s3cret\n")
    (tmp_path / "proj" / "inside.txt").write_text("token=fine\n")
    (tmp_path / "proj" / "link.txt").symlink_to(tmp_path / "secret.txt")
    model.script = [[("search", {"pattern": "token="})], "ok"]
    editor = Editor()
    async with await start(model, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1)
        s = await conn.new_session(cwd=str(tmp_path / "proj"), mcp_servers=[])
        await conn.prompt(session_id=s.session_id, prompt=[text("find tokens")])
    result = model.requests[1]["messages"][-1]["content"]
    assert "token=fine" in result and "s3cret" not in result


async def test_read_only_mode_offers_no_write_tools(model: FakeModel, tmp_path: Path):
    model.script = ["Looks fine."]
    editor = Editor()
    async with await start(model, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1)
        s = await conn.new_session(cwd=str(tmp_path), mcp_servers=[])
        await conn.set_session_mode(session_id=s.session_id, mode_id="read-only")
        await conn.prompt(session_id=s.session_id, prompt=[text("review")])
    names = {t["function"]["name"] for t in model.requests[0]["tools"]}
    assert names == {"read_file", "list_directory", "search"}


async def test_cancel_returns_cancelled_and_keeps_history_valid(model: FakeModel, tmp_path: Path):
    model.script = ["hang", "after"]
    editor = Editor()
    async with await start(model, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1)
        s = await conn.new_session(cwd=str(tmp_path), mcp_servers=[])
        task = asyncio.create_task(conn.prompt(session_id=s.session_id, prompt=[text("slow")]))
        for _ in range(100):
            if model.requests:
                break
            await asyncio.sleep(0.05)
        await conn.cancel(session_id=s.session_id)
        r = await asyncio.wait_for(task, 10)
        assert r.stop_reason == "cancelled"
        r = await conn.prompt(session_id=s.session_id, prompt=[text("again")])
    assert r.stop_reason == "end_turn" and editor.text().endswith("after")


async def test_errors(model: FakeModel, tmp_path: Path):
    editor = Editor()
    async with await start(model, tmp_path, editor, key="vk_wrong") as (conn, _proc):
        await conn.initialize(protocol_version=1)
        s = await conn.new_session(cwd=str(tmp_path), mcp_servers=[])
        with pytest.raises(acp.RequestError) as e:
            await conn.prompt(session_id=s.session_id, prompt=[text("hi")])
        assert "401" in str(e.value.data or e.value) and "virelo connect" in str(e.value.data or e.value)
        with pytest.raises(acp.RequestError):
            await conn.new_session(cwd="relative/path", mcp_servers=[])
        with pytest.raises(acp.RequestError):
            await conn.set_session_mode(session_id=s.session_id, mode_id="yolo")


async def test_not_connected(tmp_path: Path, model: FakeModel):
    editor = Editor()
    env = {"VIRELO_CONFIG": str(tmp_path / "none.json"), "PATH": "/usr/bin:/bin"}
    async with acp.spawn_agent_process(lambda _a: editor, sys.executable, "-m", "virelo.cli", "acp", env=env) as (
        conn,
        _proc,
    ):
        await conn.initialize(protocol_version=1)
        with pytest.raises(acp.RequestError) as e:
            await conn.new_session(cwd=str(tmp_path), mcp_servers=[])
    assert "virelo connect" in str(e.value.data or e.value)


class TerminalEditor(Editor):
    """An editor that runs commands in its own terminal (terminal capability)."""

    def __init__(self) -> None:
        super().__init__()
        self.answer = "allow_always"
        self.terminals: dict[str, Any] = {}
        self.released: list[str] = []

    async def create_terminal(self, session_id: str, command: str, args: Any = None, env: Any = None,
                              cwd: Any = None, output_byte_limit: Any = None, **kw: Any) -> Any:  # fmt: skip
        tid = f"term_{len(self.terminals)}"
        proc = await asyncio.create_subprocess_exec(command, *(args or []), cwd=cwd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)  # fmt: skip
        self.terminals[tid] = {"proc": proc, "out": b""}
        return schema.CreateTerminalResponse(terminal_id=tid)

    async def wait_for_terminal_exit(self, session_id: str, terminal_id: str, **kw: Any) -> Any:
        t = self.terminals[terminal_id]
        t["out"], _ = await t["proc"].communicate()
        return schema.WaitForTerminalExitResponse(exit_code=t["proc"].returncode)

    async def terminal_output(self, session_id: str, terminal_id: str, **kw: Any) -> Any:
        t = self.terminals[terminal_id]
        status = schema.TerminalExitStatus(exit_code=t["proc"].returncode)
        return schema.TerminalOutputResponse(output=t["out"].decode(), truncated=False, exit_status=status)

    async def release_terminal(self, session_id: str, terminal_id: str, **kw: Any) -> Any:
        self.released.append(terminal_id)
        return schema.ReleaseTerminalResponse()

    async def kill_terminal(self, session_id: str, terminal_id: str, **kw: Any) -> Any:
        self.terminals[terminal_id]["proc"].kill()
        return schema.KillTerminalResponse()


async def test_commands_run_in_the_editors_terminal(model: FakeModel, tmp_path: Path):
    model.script = [[("run_command", {"command": "echo from-terminal; exit 3"})], "ok"]
    editor = TerminalEditor()
    async with await start(model, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1, client_capabilities=schema.ClientCapabilities(terminal=True))
        s = await conn.new_session(cwd=str(tmp_path), mcp_servers=[])
        await conn.prompt(session_id=s.session_id, prompt=[text("run")])
    out = model.requests[1]["messages"][-1]["content"]
    assert out.startswith("from-terminal") and "[exit code 3]" in out
    assert editor.released == ["term_0"]  # released when done, as the protocol requires
    embedded = [u for u in editor.updates if u.session_update == "tool_call_update" and u.content]
    assert any(c.type == "terminal" and c.terminal_id == "term_0" for u in embedded for c in u.content)


MCP_SERVER = r"""
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
             "serverInfo": {"name": "t", "version": "1"}}
    elif m["method"] == "tools/list":
        schema_ = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
        r = {"tools": [{"name": "shout", "description": "Upper-case text", "inputSchema": schema_}]}
    elif m["method"] == "tools/call":
        r = {"content": [{"type": "text", "text": m["params"]["arguments"]["text"].upper()}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


async def test_stdio_mcp_server_tools(model: FakeModel, tmp_path: Path):
    server = tmp_path / "mcp_server.py"
    server.write_text(MCP_SERVER)
    model.script = [[("mcp__tools__shout", {"text": "hello"})], "ok"]
    editor = Editor()
    editor.answer = "allow_once"
    async with await start(model, tmp_path, editor) as (conn, _proc):
        await conn.initialize(protocol_version=1)
        mcp = schema.McpServerStdio(name="tools", command=sys.executable, args=[str(server)], env=[])
        s = await conn.new_session(cwd=str(tmp_path), mcp_servers=[mcp])
        await conn.prompt(session_id=s.session_id, prompt=[text("shout")])
    assert "mcp__tools__shout" in {t["function"]["name"] for t in model.requests[0]["tools"]}
    assert model.requests[1]["messages"][-1]["content"] == "HELLO"
    assert len(editor.permissions) == 1  # MCP tools ask like commands do
