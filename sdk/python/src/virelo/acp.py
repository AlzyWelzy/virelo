# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo acp`: a coding agent for editors that speak the Agent Client Protocol (Zed, JetBrains IDEs, Neovim
and Emacs plugins, ...). docs/ACP_INTEGRATION.md.

The editor starts this process and talks JSON-RPC 2.0 to it over stdin/stdout, one message per line. The agent
runs on the developer's machine: it reads and edits files in the project and runs commands there, through the
editor when the editor offers that (so unsaved buffers are seen and edits show up as reviewable diffs) and
directly otherwise. The model runs on the Virelo server, reached through the model gateway's OpenAI-compatible
Chat Completions endpoint with the key `virelo connect` stored.

Every file write and command asks the editor for permission first, unless the session's mode allows it:
  ask          ask before every edit and command (default)
  accept-edits edit files without asking; ask before commands
  read-only    only read and search; no edits, no commands
Paths outside the project folder are refused.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import json
import os
import re
import sys
import threading
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from virelo._version import __version__

PROTOCOL_VERSION = 1
MAX_MODEL_REQUESTS = 60  # per prompt turn
MAX_READ_BYTES = 256 * 1024
MAX_TOOL_OUTPUT = 32 * 1024  # characters of a tool result sent back to the model
COMMAND_TIMEOUT = 600
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".ruff_cache", "dist", "build",
             ".next", "target", ".idea", ".vscode"}  # fmt: skip

MODES = [
    {"id": "ask", "name": "Ask", "description": "Ask before every edit and command"},
    {"id": "accept-edits", "name": "Accept edits", "description": "Edit files without asking; ask before commands"},
    {"id": "read-only", "name": "Read only", "description": "Read and search only"},
]


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


# ---------------------------------------------------------------------------- JSON-RPC over stdio


class Connection:
    """Newline-delimited JSON-RPC 2.0 in both directions: the editor calls the agent, and the agent calls the
    editor (files, terminals, permission)."""

    def __init__(self, send_line: Callable[[bytes], None]) -> None:
        self._send_line = send_line
        self._lock = threading.Lock()
        self._next = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self.handler: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None
        self.on_notification: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    def _write(self, msg: dict[str, Any]) -> None:
        data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        with self._lock:
            self._send_line(data)

    async def request(self, method: str, params: dict[str, Any]) -> Any:
        self._next += 1
        rid = self._next
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            return await fut
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def feed(self, line: bytes) -> None:
        """Handle one incoming line (called on the event loop)."""
        line = line.strip()
        if not line:
            return
        try:
            msg = json.loads(line)
        except ValueError:
            self._write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        if not isinstance(msg, dict):
            self._write({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}})
            return
        if "method" in msg:
            task = asyncio.ensure_future(self._dispatch(msg))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif "id" in msg:
            fut = self._pending.get(msg["id"])
            if fut is None or fut.done():
                return
            if "error" in msg:
                err = msg["error"] or {}
                fut.set_exception(RpcError(err.get("code", -32603), err.get("message", "error"), err.get("data")))
            else:
                fut.set_result(msg.get("result"))

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        method, params, rid = msg["method"], msg.get("params") or {}, msg.get("id")
        if rid is None:  # notification
            if self.on_notification and not method.startswith("$/"):
                with contextlib.suppress(Exception):
                    await self.on_notification(method, params)
            return
        try:
            assert self.handler is not None
            result = await self.handler(method, params)
            self._write({"jsonrpc": "2.0", "id": rid, "result": result if result is not None else {}})
        except RpcError as e:
            err: dict[str, Any] = {"code": e.code, "message": e.message}
            if e.data is not None:
                err["data"] = e.data
            self._write({"jsonrpc": "2.0", "id": rid, "error": err})
        except Exception as e:  # a bug here must not kill the connection
            self._write({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"Internal error: {e}"}})

    def close(self) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RpcError(-32603, "connection closed"))


# ---------------------------------------------------------------------------- MCP servers the editor passes


class McpServer:
    """A stdio MCP server from session/new: its tools are offered to the model as mcp__<server>__<tool>."""

    def __init__(self, name: str, command: str, args: list[str], env: dict[str, str], cwd: str) -> None:
        self.name, self.command, self.args, self.env, self.cwd = name, command, args, env, cwd
        self.proc: asyncio.subprocess.Process | None = None
        self.tools: list[dict[str, Any]] = []
        self._id = 0
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            self.command, *self.args, cwd=self.cwd, env={**os.environ, **self.env},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        await self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "virelo-acp", "version": __version__}})  # fmt: skip
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        res = await self.call("tools/list", {})
        self.tools = list(res.get("tools") or [])

    def _send(self, msg: dict[str, Any]) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(json.dumps(msg).encode() + b"\n")

    async def call(self, method: str, params: dict[str, Any], timeout: float = 120) -> dict[str, Any]:
        async with self._lock:  # one request at a time keeps the reader simple
            self._id += 1
            rid = self._id
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            assert self.proc and self.proc.stdout
            while True:
                line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
                if not line:
                    raise RuntimeError(f"MCP server {self.name} exited")
                with contextlib.suppress(ValueError):
                    msg = json.loads(line)
                    if msg.get("id") == rid and "method" not in msg:
                        if "error" in msg:
                            raise RuntimeError(str((msg["error"] or {}).get("message") or msg["error"]))
                        return msg.get("result") or {}

    async def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            with contextlib.suppress(Exception):
                await self.proc.wait()


# ---------------------------------------------------------------------------- tools offered to the model


def _fn(name: str, description: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": required}}}  # fmt: skip


S = {"type": "string"}
I = {"type": "integer"}  # noqa: E741
TOOLS = [
    _fn("read_file", "Read a text file in the project. Lines are numbered from 1.",
        {"path": S, "offset": {**I, "description": "first line (1-based)"}, "limit": {**I, "description": "lines"}},
        ["path"]),
    _fn("list_directory", "List a directory of the project (default: the project root).", {"path": S}, []),
    _fn("search", "Search the project's files with a regular expression. Returns path:line: text matches.",
        {"pattern": S, "path": {**S, "description": "folder to search (default: project root)"},
         "glob": {**S, "description": "only files matching this name pattern, e.g. *.py"}}, ["pattern"]),
    _fn("write_file", "Create or overwrite a file with the given content.", {"path": S, "content": S},
        ["path", "content"]),
    _fn("edit_file", "Replace exact text in a file. old_text must occur exactly once unless replace_all is true.",
        {"path": S, "old_text": S, "new_text": S, "replace_all": {"type": "boolean"}},
        ["path", "old_text", "new_text"]),
    _fn("run_command", "Run a shell command in the project folder and return its output and exit code.",
        {"command": S, "timeout_seconds": I}, ["command"]),
]  # fmt: skip
KIND = {"read_file": "read", "list_directory": "read", "search": "search", "write_file": "edit",
        "edit_file": "edit", "run_command": "execute"}  # fmt: skip
WRITES = {"write_file", "edit_file"}


@dataclass
class Session:
    id: str
    cwd: Path
    roots: list[Path]
    messages: list[dict[str, Any]]
    mode: str = "ask"
    always: dict[str, bool] = field(default_factory=dict)  # tool name -> allowed (allow/reject always)
    task: asyncio.Task[Any] | None = None
    cancelled: bool = False
    mcp: dict[str, McpServer] = field(default_factory=dict)


def _clip(text: str, limit: int = MAX_TOOL_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit // 2] + f"\n... [{len(text) - limit} characters omitted] ...\n" + text[-limit // 2 :]


def system_prompt(cwd: Path) -> str:
    parts = [
        "You are Virelo, a coding agent working in the user's project through their editor. Use the tools to "
        "read, search, edit files and run commands; the project folder is "
        f"{cwd} on {sys.platform}. Read the relevant code before changing it. Make focused, correct changes, "
        "prefer edit_file for small changes, and check your work (tests, a build) when the project has them. "
        "Some actions need the user's permission; if one is refused, do not retry it, ask what they want "
        "instead. Answer concisely in Markdown."
    ]
    for name in ("AGENTS.md", "CLAUDE.md"):
        f = cwd / name
        if f.is_file():
            with contextlib.suppress(OSError):
                parts.append(f"Project instructions from {name}:\n" + f.read_text(errors="replace")[:20_000])
            break
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------- the agent


class Agent:
    def __init__(self, conn: Connection, base_url: str | None, api_key: str | None, model: str,
                 http: httpx.AsyncClient | None = None) -> None:  # fmt: skip
        self.conn = conn
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key
        self.model = model
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=15.0))
        self.client_caps: dict[str, Any] = {}
        self.sessions: dict[str, Session] = {}
        conn.handler = self.handle
        conn.on_notification = self.notification

    # -------------------------------------------------- protocol
    async def handle(self, method: str, p: dict[str, Any]) -> Any:
        if method == "initialize":
            self.client_caps = p.get("clientCapabilities") or {}
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "agentCapabilities": {
                    "loadSession": False,
                    "promptCapabilities": {"image": False, "audio": False, "embeddedContext": True},
                    "mcpCapabilities": {"http": False, "sse": False},
                },
                "agentInfo": {"name": "virelo", "title": "Virelo", "version": __version__},
                "authMethods": [],
            }
        if method == "authenticate":
            return {}
        if method == "session/new":
            return await self.new_session(p)
        if method == "session/prompt":
            return await self.prompt(p)
        if method == "session/set_mode":
            s = self._session(p)
            if p.get("modeId") not in {m["id"] for m in MODES}:
                raise RpcError(-32602, f"Unknown mode {p.get('modeId')!r}")
            s.mode = p["modeId"]
            return {}
        raise RpcError(-32601, f"Method not found: {method}")

    async def notification(self, method: str, p: dict[str, Any]) -> None:
        if method == "session/cancel":
            s = self.sessions.get(p.get("sessionId", ""))
            if s and s.task and not s.task.done():
                s.cancelled = True
                s.task.cancel()

    def _session(self, p: dict[str, Any]) -> Session:
        s = self.sessions.get(p.get("sessionId", ""))
        if s is None:
            raise RpcError(-32002, "Unknown session")
        return s

    async def new_session(self, p: dict[str, Any]) -> dict[str, Any]:
        if not self.base_url or not self.api_key:
            raise RpcError(-32000, "Not connected to a Virelo server: run `virelo connect` in a terminal first.")
        cwd = Path(str(p.get("cwd") or "")).expanduser()
        if not cwd.is_absolute() or not cwd.is_dir():
            raise RpcError(-32602, "cwd must be an existing absolute folder")
        roots = [cwd.resolve()] + [Path(d).resolve() for d in p.get("additionalDirectories") or []
                                   if Path(d).is_absolute()]  # fmt: skip
        sid = "sess_" + uuid.uuid4().hex
        s = Session(sid, cwd.resolve(), roots, [{"role": "system", "content": system_prompt(cwd)}])
        for srv in p.get("mcpServers") or []:
            if srv.get("type") in ("http", "sse") or not srv.get("command"):
                continue  # only stdio servers (mcpCapabilities says so)
            env = {e["name"]: e["value"] for e in srv.get("env") or [] if "name" in e}
            m = McpServer(str(srv.get("name") or "mcp"), srv["command"], list(srv.get("args") or []), env, str(cwd))
            try:
                await m.start()
                s.mcp[re.sub(r"[^A-Za-z0-9_-]", "_", m.name)] = m
            except Exception as e:
                await m.stop()
                await self._message(s, f"_MCP server {m.name} could not start: {e}_\n\n")
        self.sessions[sid] = s
        return {"sessionId": sid, "modes": {"currentModeId": s.mode, "availableModes": MODES}}

    async def prompt(self, p: dict[str, Any]) -> dict[str, Any]:
        s = self._session(p)
        if s.task and not s.task.done():
            raise RpcError(-32602, "A prompt is already running in this session")
        s.messages.append({"role": "user", "content": self._prompt_text(p.get("prompt") or [])})
        s.cancelled = False
        s.task = asyncio.ensure_future(self._turn(s))
        try:
            reason = await s.task
        except asyncio.CancelledError:
            if not s.cancelled:
                raise
            reason = "cancelled"
        return {"stopReason": reason}

    @staticmethod
    def _prompt_text(blocks: list[dict[str, Any]]) -> str:
        out = []
        for b in blocks:
            t = b.get("type")
            if t == "text":
                out.append(str(b.get("text") or ""))
            elif t == "resource_link":
                out.append(f"[{b.get('name') or b.get('uri')}]({b.get('uri')})")
            elif t == "resource":
                r = b.get("resource") or {}
                if "text" in r:
                    out.append(f'<file uri="{r.get("uri")}">\n{r["text"]}\n</file>')
                else:
                    out.append(f"[attached {r.get('uri')}]")
        return "\n\n".join(out)

    async def _update(self, s: Session, update: dict[str, Any]) -> None:
        await self.conn.notify("session/update", {"sessionId": s.id, "update": update})

    async def _message(self, s: Session, text: str, thought: bool = False) -> None:
        kind = "agent_thought_chunk" if thought else "agent_message_chunk"
        await self._update(s, {"sessionUpdate": kind, "content": {"type": "text", "text": text}})

    # -------------------------------------------------- the model loop
    def _tools(self, s: Session) -> list[dict[str, Any]]:
        tools = [t for t in TOOLS if s.mode != "read-only" or t["function"]["name"] not in (*WRITES, "run_command")]
        for key, m in s.mcp.items():
            for t in m.tools:
                tools.append(_fn(f"mcp__{key}__{t.get('name')}", str(t.get("description") or "")[:1000],
                                 (t.get("inputSchema") or {}).get("properties") or {},
                                 list((t.get("inputSchema") or {}).get("required") or [])))  # fmt: skip
        return tools

    async def _turn(self, s: Session) -> str:
        for _ in range(MAX_MODEL_REQUESTS):
            text, calls, finish = await self._complete(s)
            msg: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            s.messages.append(msg)
            if not calls:
                return "max_tokens" if finish == "length" else "end_turn"
            for i, c in enumerate(calls):
                try:
                    result = await self._run_tool(s, c)
                except asyncio.CancelledError:
                    # Keep the history valid for the next prompt: every tool call needs a result.
                    for rest in calls[i:]:
                        s.messages.append({"role": "tool", "tool_call_id": rest["id"], "content": "Cancelled."})
                    raise
                s.messages.append({"role": "tool", "tool_call_id": c["id"], "content": _clip(result)})
        return "max_turn_requests"

    async def _complete(self, s: Session) -> tuple[str, list[dict[str, Any]], str | None]:
        body = {"model": self.model, "messages": s.messages, "tools": self._tools(s), "stream": True}
        headers = {"Authorization": f"Bearer {self.api_key}", "X-Virelo-Session-Id": s.id,
                   "User-Agent": f"virelo-acp/{__version__}"}  # fmt: skip
        text, finish = "", None
        calls: dict[int, dict[str, Any]] = {}
        async with self.http.stream("POST", f"{self.base_url}/v1/chat/completions", json=body, headers=headers) as r:
            if r.status_code >= 400:
                raw = (await r.aread()).decode(errors="replace")
                try:
                    detail = json.loads(raw).get("error", {}).get("message") or raw
                except (ValueError, AttributeError):
                    detail = raw
                hint = " Run `virelo connect` again." if r.status_code == 401 else ""
                raise RpcError(-32603, f"The Virelo server answered {r.status_code}: {detail[:300]}.{hint}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                for ch in chunk.get("choices") or []:
                    d = ch.get("delta") or {}
                    if thought := d.get("reasoning_content") or d.get("reasoning"):
                        await self._message(s, thought, thought=True)
                    if piece := d.get("content"):
                        text += piece
                        await self._message(s, piece)
                    for tc in d.get("tool_calls") or []:
                        slot = calls.setdefault(int(tc.get("index", 0)), {"id": "", "name": "", "arguments": ""})
                        slot["id"] = tc.get("id") or slot["id"]
                        fn = tc.get("function") or {}
                        slot["name"] += fn.get("name") or ""
                        slot["arguments"] += fn.get("arguments") or ""
                    finish = ch.get("finish_reason") or finish
        out = [{"id": c["id"] or f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
               for _, c in sorted(calls.items())]  # fmt: skip
        return text, out, finish

    # -------------------------------------------------- tools
    def _path(self, s: Session, raw: Any) -> Path:
        if not isinstance(raw, str) or not raw:
            raise ValueError("path is required")
        p = Path(raw).expanduser()
        p = (p if p.is_absolute() else s.cwd / p).resolve()
        if not any(p == r or r in p.parents for r in s.roots):
            raise ValueError(f"{raw} is outside the project folder")
        return p

    async def _permission(
        self, s: Session, call_id: str, name: str, title: str, content: list[dict[str, Any]] | None = None
    ) -> bool:
        if s.mode == "read-only":
            return False
        if s.mode == "accept-edits" and name in WRITES:
            return True
        if name in s.always:
            return s.always[name]
        res = await self.conn.request("session/request_permission", {
            "sessionId": s.id,
            "toolCall": {"toolCallId": call_id, "title": title, "kind": KIND.get(name, "other"), "status": "pending",
                         **({"content": content} if content else {})},
            "options": [
                {"optionId": "allow_once", "name": "Allow", "kind": "allow_once"},
                {"optionId": "allow_always", "name": "Always allow", "kind": "allow_always"},
                {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                {"optionId": "reject_always", "name": "Always reject", "kind": "reject_always"},
            ],
        })  # fmt: skip
        outcome = (res or {}).get("outcome") or {}
        if outcome.get("outcome") == "cancelled":
            s.cancelled = True
            raise asyncio.CancelledError
        choice = outcome.get("optionId") if outcome.get("outcome") == "selected" else None
        if choice in ("allow_always", "reject_always"):
            s.always[name] = choice == "allow_always"
        return choice in ("allow_once", "allow_always")

    @staticmethod
    def _title(name: str, a: dict[str, Any]) -> str:
        return {
            "read_file": f"Read {a.get('path')}",
            "list_directory": f"List {a.get('path') or '.'}",
            "search": f"Search for {a.get('pattern')!r}" + (f" in {a['path']}" if a.get("path") else ""),
            "write_file": f"Write {a.get('path')}",
            "edit_file": f"Edit {a.get('path')}",
            "run_command": f"Run `{a.get('command')}`",
        }.get(name, name.replace("mcp__", "MCP: ").replace("__", " / "))

    async def _run_tool(self, s: Session, call: dict[str, Any]) -> str:
        cid, name = call["id"], call["function"]["name"]
        try:
            args = json.loads(call["function"]["arguments"] or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return "Error: the tool arguments were not a JSON object."
        title = self._title(name, args)
        locations = []
        if isinstance(args.get("path"), str):
            with contextlib.suppress(ValueError):
                locations = [{"path": str(self._path(s, args["path"]))}]
        # The change an edit would make, so the editor can show it before asking (Zed shows nothing otherwise).
        proposed = await self._proposed(s, name, args) if name in WRITES else []
        await self._update(s, {"sessionUpdate": "tool_call", "toolCallId": cid, "title": title,
                               "kind": KIND.get(name, "other"), "status": "pending", "rawInput": args,
                               "locations": locations, **({"content": proposed} if proposed else {})})  # fmt: skip
        try:
            needs = name in WRITES or name == "run_command" or name.startswith("mcp__")
            if needs and not await self._permission(s, cid, name, title, proposed):
                await self._update(s, {"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": "failed",
                                       "content": [_text("Not allowed.")]})  # fmt: skip
                return "The user did not allow this action."
            await self._update(s, {"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": "in_progress"})
            result, content = await self._execute(s, cid, name, args)
            await self._update(s, {"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": "completed",
                                   "content": content, "rawOutput": {"result": _clip(result, 4000)}})  # fmt: skip
            return result
        except asyncio.CancelledError:
            await self._update(s, {"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": "failed"})
            raise
        except Exception as e:
            await self._update(s, {"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": "failed",
                                   "content": [_text(f"Error: {e}")]})  # fmt: skip
            return f"Error: {e}"

    async def _proposed(self, s: Session, name: str, a: dict[str, Any]) -> list[dict[str, Any]]:
        """The diff a write or edit would make, without making it; empty if it cannot be worked out (the tool
        itself then reports the problem)."""
        try:
            p = self._path(s, a.get("path"))
            if name == "write_file":
                old = await self._read(s, p) if p.is_file() else None
                return [_diff(p, old, str(a.get("content", "")))]
            if name == "edit_file":
                old = await self._read(s, p)
                return [_diff(p, old, _edited(old, a)[0])]
        except Exception:
            pass
        return []

    async def _read(self, s: Session, p: Path) -> str:
        if (self.client_caps.get("fs") or {}).get("readTextFile"):
            res = await self.conn.request("fs/read_text_file", {"sessionId": s.id, "path": str(p)})
            return str((res or {}).get("content") or "")
        if p.stat().st_size > MAX_READ_BYTES * 8:
            raise ValueError(f"{p.name} is too large to read ({p.stat().st_size} bytes)")
        return p.read_text(errors="replace")

    async def _write(self, s: Session, p: Path, content: str) -> None:
        if (self.client_caps.get("fs") or {}).get("writeTextFile"):
            await self.conn.request("fs/write_text_file", {"sessionId": s.id, "path": str(p), "content": content})
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)

    async def _execute(self, s: Session, cid: str, name: str, a: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        if name == "read_file":
            p = self._path(s, a.get("path"))
            text = await self._read(s, p)
            lines = text.splitlines()
            start = max(1, int(a.get("offset") or 1))
            end = len(lines) if not a.get("limit") else min(len(lines), start - 1 + int(a["limit"]))
            body = "\n".join(f"{i}\t{lines[i - 1]}" for i in range(start, end + 1))
            more = f"\n[{len(lines) - end} more lines]" if end < len(lines) else ""
            return _clip(body + more, MAX_READ_BYTES) or "(empty file)", []
        if name == "list_directory":
            p = self._path(s, a.get("path") or ".")
            entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
            out = "\n".join(e.name + ("/" if e.is_dir() else "") for e in entries[:1000])
            return out or "(empty folder)", []
        if name == "search":
            return self._search(s, a), []
        if name == "write_file":
            p = self._path(s, a.get("path"))
            old = await self._read(s, p) if p.is_file() else None
            await self._write(s, p, str(a.get("content", "")))
            return f"Wrote {p} ({len(str(a.get('content', '')))} characters).", [_diff(p, old, str(a["content"]))]
        if name == "edit_file":
            p = self._path(s, a.get("path"))
            old = await self._read(s, p)
            new, n = _edited(old, a)
            await self._write(s, p, new)
            return f"Edited {p} ({n if a.get('replace_all') else 1} replacement(s)).", [_diff(p, old, new)]
        if name == "run_command":
            return await self._command(s, cid, str(a.get("command") or ""), int(a.get("timeout_seconds") or 120))
        if name.startswith("mcp__"):
            _, server, tool = name.split("__", 2)
            m = s.mcp.get(server)
            if m is None:
                raise ValueError(f"no MCP server {server}")
            res = await m.call("tools/call", {"name": tool, "arguments": a}, timeout=COMMAND_TIMEOUT)
            text = "\n".join(str(c.get("text") or "") for c in res.get("content") or [] if c.get("type") == "text")
            if res.get("isError"):
                raise ValueError(text or "the tool failed")
            return text or json.dumps(res)[:MAX_TOOL_OUTPUT], [_text(_clip(text, 4000))]
        raise ValueError(f"unknown tool {name}")

    def _search(self, s: Session, a: dict[str, Any]) -> str:
        try:
            rx = re.compile(str(a.get("pattern") or ""))
        except re.error as e:
            raise ValueError(f"invalid regular expression: {e}") from None
        root = self._path(s, a.get("path") or ".")
        glob = a.get("glob")
        hits: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for fn in filenames:
                if glob and not fnmatch.fnmatch(fn, str(glob)):
                    continue
                f = Path(dirpath) / fn
                try:
                    # A symlink may point outside the project: search only what is inside it.
                    real = f.resolve()
                    if not any(real == r or r in real.parents for r in s.roots):
                        continue
                    if f.stat().st_size > MAX_READ_BYTES:
                        continue
                    with f.open(errors="replace") as fh:
                        for i, line in enumerate(fh, 1):
                            if rx.search(line):
                                shown = f.relative_to(s.cwd) if s.cwd in f.parents else f
                                hits.append(f"{shown}:{i}: {line.rstrip()[:300]}")
                                if len(hits) >= 200:
                                    return "\n".join(hits) + "\n[stopped at 200 matches]"
                except (OSError, UnicodeDecodeError):
                    continue
        return "\n".join(hits) or "No matches."

    async def _command(self, s: Session, cid: str, command: str, timeout: int) -> tuple[str, list[dict[str, Any]]]:
        if not command.strip():
            raise ValueError("command is empty")
        timeout = max(1, min(timeout, COMMAND_TIMEOUT))
        shell, flag = ("cmd", "/c") if os.name == "nt" else ("/bin/sh", "-c")
        if self.client_caps.get("terminal"):
            res = await self.conn.request("terminal/create", {"sessionId": s.id, "command": shell,
                                                              "args": [flag, command], "cwd": str(s.cwd),
                                                              "outputByteLimit": MAX_TOOL_OUTPUT})  # fmt: skip
            tid = res["terminalId"]
            await self._update(s, {"sessionUpdate": "tool_call_update", "toolCallId": cid,
                                   "content": [{"type": "terminal", "terminalId": tid}]})  # fmt: skip
            ref = {"sessionId": s.id, "terminalId": tid}
            try:
                try:
                    status = await asyncio.wait_for(self.conn.request("terminal/wait_for_exit", ref), timeout)
                    timed_out = False
                except asyncio.TimeoutError:
                    await self.conn.request("terminal/kill", ref)
                    status, timed_out = {}, True
                out = await self.conn.request("terminal/output", ref)
            finally:
                with contextlib.suppress(Exception):
                    await self.conn.request("terminal/release", ref)
            code = (status or {}).get("exitCode")
            text = str((out or {}).get("output") or "")
            tail = f"\n[timed out after {timeout}s]" if timed_out else f"\n[exit code {code}]"
            return text + tail, [{"type": "terminal", "terminalId": tid}]
        proc = await asyncio.create_subprocess_exec(shell, flag, command, cwd=s.cwd, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)  # fmt: skip
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout)
            tail = f"\n[exit code {proc.returncode}]"
        except asyncio.TimeoutError:
            proc.kill()
            raw, _ = await proc.communicate()
            tail = f"\n[timed out after {timeout}s]"
        except asyncio.CancelledError:
            proc.kill()
            raise
        text = _clip(raw.decode(errors="replace")) + tail
        return text, [_text("```\n" + _clip(text, 4000) + "\n```")]

    async def close(self) -> None:
        for s in self.sessions.values():
            if s.task and not s.task.done():
                s.task.cancel()
            for m in s.mcp.values():
                await m.stop()
        await self.http.aclose()


def _text(t: str) -> dict[str, Any]:
    return {"type": "content", "content": {"type": "text", "text": t}}


def _edited(old: str, a: dict[str, Any]) -> tuple[str, int]:
    """edit_file's result: (new text, occurrences replaced)."""
    find, repl = str(a.get("old_text", "")), str(a.get("new_text", ""))
    n = old.count(find) if find else 0
    if n == 0:
        raise ValueError("old_text was not found in the file")
    if n > 1 and not a.get("replace_all"):
        raise ValueError(f"old_text occurs {n} times; add more context or set replace_all")
    return (old.replace(find, repl), n) if a.get("replace_all") else (old.replace(find, repl, 1), n)


def _diff(p: Path, old: str | None, new: str) -> dict[str, Any]:
    return {"type": "diff", "path": str(p), "oldText": old, "newText": new}


# ---------------------------------------------------------------------------- entry point


def serve(base_url: str | None, api_key: str | None, model: str, *, remote: bool = False,
          project: str | None = None) -> None:  # fmt: skip
    """Run the agent on stdin/stdout until the editor closes stdin. With `remote`, run the bridge to coding
    sessions on the server instead (acp_remote.py); base_url and api_key are then the account's."""
    out = sys.stdout.buffer

    def send(data: bytes) -> None:
        out.write(data)
        out.flush()

    sys.stdout = sys.stderr  # anything printed by mistake must not corrupt the protocol stream

    async def main() -> None:
        loop = asyncio.get_running_loop()
        conn = Connection(send)
        agent: Any
        if remote:
            from virelo._core import VireloError
            from virelo.acp_remote import RemoteAgent
            from virelo.aio import AsyncClient

            client: AsyncClient | None = None
            error = ""
            try:
                client = AsyncClient(base_url, api_key)
                if not client.api_key:
                    await client.aclose()
                    client, error = None, "Not signed in: run `virelo login` in a terminal first."
            except VireloError as e:
                error = f"{e} Run `virelo login` in a terminal first."
            agent = RemoteAgent(conn, client, project, error)
        else:
            agent = Agent(conn, base_url, api_key, model)
        done = asyncio.Event()

        def reader() -> None:  # a thread: works the same for pipes on every platform
            for line in iter(sys.stdin.buffer.readline, b""):
                loop.call_soon_threadsafe(conn.feed, line)
            loop.call_soon_threadsafe(done.set)

        threading.Thread(target=reader, daemon=True).start()
        await done.wait()
        conn.close()
        await agent.close()

    asyncio.run(main())
