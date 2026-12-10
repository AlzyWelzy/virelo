# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo acp --remote`: the editor talks the Agent Client Protocol to this process, and the agent works on the
Virelo server, in a coding session of a project there (docs/ACP_INTEGRATION.md, docs/CODING_SESSIONS.md).

This process is only a bridge. It turns ACP requests into Virelo API calls and the session's live events into
ACP updates, authenticated with the account key from `virelo login`. Nothing runs here: no model, no agent loop,
no tools. The agent reads, edits, runs commands and commits in the session's worktree on the server, on its own
branch. The editor's local files are not changed; after each turn, the editor is shown what the turn changed on
the branch.

ACP session = Virelo coding session (its id is the session id), so a session started in the editor can be
listed, loaded and continued later, from the editor, the web IDE or `virelo session`.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from virelo._core import AuthenticationError, NotFoundError, VireloError
from virelo._version import __version__
from virelo.acp import PROTOCOL_VERSION, Agent, Connection, RpcError
from virelo.aio import AsyncClient

MAX_TOOL_TEXT = 4000  # characters of a tool result shown in the editor
MAX_PATCH = 60_000  # characters of a turn's changes shown in the editor
DEFAULT_TITLE = "Editor session"
KINDS = {
    "read_file": "read", "list_files": "read", "list_directory": "read", "code_map": "read", "symbols": "read",
    "search": "search", "search_code": "search", "grep": "search", "references": "search",
    "write_file": "edit", "apply_patch": "edit", "edit_file": "edit",
    "run_command": "execute", "run_tests": "execute", "start_process": "execute",
    "delegate": "think", "web_search": "fetch", "web_fetch": "fetch",
}  # fmt: skip


@dataclass
class RemoteSession:
    id: str
    cwd: Path
    title: str
    task: asyncio.Task[Any] | None = None
    run_id: str | None = None
    cancelled: bool = False
    plan: list[dict[str, Any]] = field(default_factory=list)
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)  # tool call id -> name, args
    mcp_note: str = ""


def _text(t: str) -> dict[str, Any]:
    return {"type": "content", "content": {"type": "text", "text": t}}


def _patches(patch: str) -> dict[str, str]:
    """A unified diff split per file: path -> that file's part."""
    out: dict[str, str] = {}
    for part in re.split(r"(?m)^(?=diff --git )", patch or ""):
        m = re.match(r"diff --git a/(.+?) b/(.+)$", part.split("\n", 1)[0])
        if m:
            out[m.group(2)] = part
    return out


def _git_remote(cwd: Path) -> str:
    """owner/repo of the folder's `origin` remote, or "" (best effort; only reads the local git config)."""
    try:
        url = subprocess.run(
            ["git", "-C", str(cwd), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5, check=False,
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", url)
    return m.group(1).lower() if m else ""


class RemoteAgent:
    def __init__(self, conn: Connection, client: AsyncClient | None, project: str | None = None,
                 error: str = "") -> None:  # fmt: skip
        self.conn = conn
        self.c = client
        self.project_hint = project
        self.error = error  # why there is no client (not signed in)
        self.projects: dict[str, str] = {}  # cwd -> project id
        self.sessions: dict[str, RemoteSession] = {}
        self.client_name = "editor"
        conn.handler = self.handle
        conn.on_notification = self.notification

    # -------------------------------------------------- protocol
    async def handle(self, method: str, p: dict[str, Any]) -> Any:
        if method == "initialize":
            info = p.get("clientInfo") or {}
            self.client_name = str(info.get("title") or info.get("name") or "editor")
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "agentCapabilities": {
                    "loadSession": True,
                    "promptCapabilities": {"image": False, "audio": False, "embeddedContext": True},
                    "mcpCapabilities": {"http": False, "sse": False},
                    "sessionCapabilities": {"list": {}, "resume": {}, "close": {}},
                },
                "agentInfo": {"name": "virelo-remote", "title": "Virelo (on the server)", "version": __version__},
                "authMethods": [],
            }
        if method == "authenticate":
            return {}
        try:
            if method == "session/new":
                return await self.new_session(p)
            if method == "session/list":
                return await self.list_sessions(p)
            if method == "session/load":
                return await self.open_session(p, replay=True)
            if method == "session/resume":
                return await self.open_session(p, replay=False)
            if method == "session/close":
                return await self.close_session(p)
            if method == "session/prompt":
                return await self.prompt(p)
        except AuthenticationError as e:
            raise RpcError(-32000, "Virelo refused the key: run `virelo login` in a terminal.", str(e)) from e
        except NotFoundError as e:
            raise RpcError(-32002, f"Not found on the Virelo server: {e.message}") from e
        except VireloError as e:
            raise RpcError(-32603, str(e)) from e
        raise RpcError(-32601, f"Method not found: {method}")

    async def notification(self, method: str, p: dict[str, Any]) -> None:
        if method == "session/cancel":
            s = self.sessions.get(str(p.get("sessionId") or ""))
            if s and s.task and not s.task.done() and self.c is not None:
                s.cancelled = True
                with contextlib.suppress(VireloError):
                    await self.c.coding.cancel(s.id)

    def _client(self) -> AsyncClient:
        if self.c is None:
            raise RpcError(-32000, self.error or "Not signed in: run `virelo login` in a terminal first.")
        return self.c

    @staticmethod
    def _cwd(p: dict[str, Any]) -> Path:
        cwd = Path(str(p.get("cwd") or "")).expanduser()
        if not cwd.is_absolute():
            raise RpcError(-32602, "cwd must be an absolute path")
        return cwd

    async def _project(self, cwd: Path) -> str:
        """The Virelo project for this folder: --project, else the one whose GitHub repository is the folder's
        `origin`, else the one named like the folder."""
        key = str(cwd)
        if key in self.projects:
            return self.projects[key]
        projects = await self._client().coding.projects()
        hint = self.project_hint
        if hint:
            found = next((x for x in projects if hint in (x.id, x.name)), None)
            if found is None:
                raise RpcError(-32602, f"No project '{hint}' in your Virelo workspace (see `virelo projects`).")
        else:
            remote = _git_remote(cwd)
            found = next((x for x in projects if remote and (x.github_repo or "").lower() == remote), None)
            found = found or next((x for x in projects if x.name.lower() == cwd.name.lower()), None)
            if found is None:
                raise RpcError(
                    -32602,
                    f"No Virelo project for {cwd}: none uses its git remote or is named {cwd.name!r}. Start the "
                    "agent with `virelo acp --remote --project NAME`.",
                )
        self.projects[key] = found.id
        return found.id

    # -------------------------------------------------- sessions
    async def new_session(self, p: dict[str, Any]) -> dict[str, Any]:
        cwd = self._cwd(p)
        pid = await self._project(cwd)
        cs, _ = await self._client().coding.create_session(pid, f"{DEFAULT_TITLE} ({self.client_name})")
        s = RemoteSession(cs.id, cwd, cs.title)
        names = [str(m.get("name") or "?") for m in p.get("mcpServers") or []]
        if names:
            s.mcp_note = (
                f"_The editor's MCP servers ({', '.join(names)}) are not used: this agent runs on the Virelo "
                "server, with the tools of its coding sessions._\n\n"
            )
        self.sessions[s.id] = s
        return {"sessionId": s.id}

    async def list_sessions(self, p: dict[str, Any]) -> dict[str, Any]:
        if not p.get("cwd"):
            raise RpcError(-32602, "session/list needs cwd: the folder decides the Virelo project")
        cwd = self._cwd(p)
        pid = await self._project(cwd)
        status = {"include": "all", "only": "archived"}.get(str(p.get("archived") or ""), "active")
        rows = await self._client().coding.sessions(pid, status=status, limit=100)
        out = []
        for r in rows:
            info: dict[str, Any] = {"sessionId": r.id, "cwd": str(cwd), "title": r.title, "updatedAt": r.updated_at}
            if r.status == "archived":
                info["archived"] = True
            out.append(info)
        return {"sessions": out}

    async def open_session(self, p: dict[str, Any], replay: bool) -> dict[str, Any]:
        cwd = self._cwd(p)
        sid = str(p.get("sessionId") or "")
        cs = await self._client().coding.session(sid)
        if cs.status != "active":
            raise RpcError(-32602, f"The session is {cs.status}; unarchive it in Virelo first.")
        s = self.sessions.get(sid) or RemoteSession(cs.id, cwd, cs.title)
        s.cwd = cwd
        self.sessions[sid] = s
        if replay:
            detail = await self._client().conversations.get(cs.conversation_id)
            for m in detail.messages:
                await self._replay(s, m)
            s.plan, s.calls = [], {}
        latest = cs.latest_run
        if latest is not None and not latest.done and (s.task is None or s.task.done()):
            s.task = asyncio.ensure_future(self._follow(s, latest.id))  # a turn still running: follow it
        return {}

    async def close_session(self, p: dict[str, Any]) -> dict[str, Any]:
        s = self.sessions.pop(str(p.get("sessionId") or ""), None)
        if s and s.task and not s.task.done():
            s.task.cancel()  # stop following; the session itself stays on the server
        return {}

    async def _replay(self, s: RemoteSession, m: Any) -> None:
        if m.role == "user":
            content = {"type": "text", "text": m.content}
            await self._update(s, {"sessionUpdate": "user_message_chunk", "content": content})
            return
        if m.role != "assistant":
            return
        for part in m.parts or []:
            kind = part.get("type")
            if kind == "thinking" and part.get("content"):
                await self._message(s, str(part["content"]), thought=True)
            elif kind == "tool_call":
                await self._tool_call(s, str(part.get("id") or ""), str(part.get("name") or ""), part.get("args"),
                                      status="completed")  # fmt: skip
        if m.content:
            await self._message(s, m.content)

    # -------------------------------------------------- turns
    async def prompt(self, p: dict[str, Any]) -> dict[str, Any]:
        s = self.sessions.get(str(p.get("sessionId") or ""))
        if s is None:
            raise RpcError(-32002, "Unknown session: create, load or resume it first")
        if s.task and not s.task.done():
            raise RpcError(-32602, "A prompt is already running in this session")
        text = Agent._prompt_text(p.get("prompt") or [])
        c = self._client()
        if s.title.startswith(DEFAULT_TITLE) and text.strip():
            s.title = text.strip().split("\n", 1)[0][:80]
            with contextlib.suppress(VireloError):
                await c.coding.rename_session(s.id, s.title)
                await self._update(s, {"sessionUpdate": "session_info_update", "title": s.title})
        if s.mcp_note:
            await self._message(s, s.mcp_note)
            s.mcp_note = ""
        before = await self._changes(s)
        s.cancelled, s.plan, s.calls = False, [], {}
        _, run = await c.coding.send(s.id, text)
        s.task = asyncio.ensure_future(self._follow(s, run.id))
        try:
            status, error = await s.task
        except asyncio.CancelledError:
            if not s.cancelled:
                raise
            status, error = "cancelled", ""
        await self._report_changes(s, before)
        if status == "succeeded":
            return {"stopReason": "end_turn"}
        if status == "cancelled" or s.cancelled:
            return {"stopReason": "cancelled"}
        raise RpcError(-32603, f"The agent's turn {status} on the server: {error or 'no details'}")

    async def _follow(self, s: RemoteSession, run_id: str) -> tuple[str, str]:
        """Stream a run's events to the editor until it ends; returns (status, error)."""
        c = self._client()
        s.run_id = run_id
        final = None
        async for ev in c.runs.events(run_id):
            if ev.type == "text" and ev.delta:
                await self._message(s, ev.delta)
            elif ev.type == "thinking" and ev.delta:
                await self._message(s, ev.delta, thought=True)
            elif ev.type == "tool_call":
                await self._tool_call(s, ev.id or "", ev.name or "", ev.args)
            elif ev.type == "tool_result":
                await self._tool_result(s, ev.id or "", ev.content or "")
            elif ev.type == "notice" and ev.message:
                await self._message(s, f"\n\n_{ev.message}_\n\n")
            elif ev.type == "done":
                final = ev.run
        if final is None or not final.done:  # the stream gave up before the end: ask for the outcome
            final = await c.runs.wait(run_id, timeout=24 * 3600, poll_interval=3)
        return final.status, final.error or ""

    async def _tool_call(self, s: RemoteSession, cid: str, name: str, args: Any, status: str = "in_progress") -> None:
        a = args if isinstance(args, dict) else {}
        s.calls[cid] = {"name": name, "args": a}
        if name == "delegate":
            s.plan.append({
                "content": f"{a.get('specialist', 'specialist')}: {str(a.get('task') or '')[:300]}",
                "priority": "medium",
                "status": "completed" if status == "completed" else "in_progress",
                "_id": cid,
            })  # fmt: skip
            await self._plan(s)
        update: dict[str, Any] = {
            "sessionUpdate": "tool_call",
            "toolCallId": cid,
            "title": self._title(name, a),
            "kind": KINDS.get(name, "other"),
            "status": status,
            "rawInput": a,
        }
        path = a.get("path")
        if isinstance(path, str) and path:
            update["locations"] = [{"path": str(s.cwd / path.lstrip("/"))}]
        await self._update(s, update)

    async def _tool_result(self, s: RemoteSession, cid: str, content: str) -> None:
        call = s.calls.get(cid) or {}
        failed = content.startswith(("Error", "error:"))
        for entry in s.plan:
            if entry.get("_id") == cid:
                entry["status"] = "completed"
                await self._plan(s)
        text = content if len(content) <= MAX_TOOL_TEXT else content[: MAX_TOOL_TEXT - 1] + "…"
        update: dict[str, Any] = {
            "sessionUpdate": "tool_call_update",
            "toolCallId": cid,
            "status": "failed" if failed else "completed",
            "content": [_text(text)] if text else [],
        }
        if call.get("name"):
            update["kind"] = KINDS.get(call["name"], "other")
        await self._update(s, update)

    async def _plan(self, s: RemoteSession) -> None:
        entries = [{k: v for k, v in e.items() if not k.startswith("_")} for e in s.plan]
        await self._update(s, {"sessionUpdate": "plan", "entries": entries})

    async def _changes(self, s: RemoteSession) -> dict[str, str]:
        """The session's changes since it started, per file (empty if they cannot be read)."""
        try:
            ch = await self._client().coding.changes(s.id, patch=True)
        except VireloError:
            return {}
        return _patches(str(ch.get("patch") or ""))

    async def _report_changes(self, s: RemoteSession, before: dict[str, str]) -> None:
        """Show the editor what this turn changed on the session's branch, as one edit tool call."""
        after = await self._changes(s)
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        if not changed:
            return
        patch = "".join(after.get(k, f"(back as it was when the session started: {k})\n") for k in changed)
        if len(patch) > MAX_PATCH:
            patch = patch[:MAX_PATCH] + "\n… (more in `virelo session diff`)\n"
        await self._update(s, {
            "sessionUpdate": "tool_call",
            "toolCallId": f"changes-{s.run_id}",
            "title": f"Changed {len(changed)} file(s) on the session's branch (not in your local files)",
            "kind": "edit",
            "status": "completed",
            "locations": [{"path": str(s.cwd / k)} for k in changed],
            "content": [_text(f"```diff\n{patch}\n```")],
        })  # fmt: skip

    @staticmethod
    def _title(name: str, a: dict[str, Any]) -> str:
        if name == "delegate":
            return f"Asking the {a.get('specialist', 'specialist')} agent"
        for k in ("path", "command", "query", "pattern"):
            if isinstance(a.get(k), str) and a[k]:
                return f"{name}: {a[k][:120]}"
        return name

    async def _update(self, s: RemoteSession, update: dict[str, Any]) -> None:
        await self.conn.notify("session/update", {"sessionId": s.id, "update": update})

    async def _message(self, s: RemoteSession, text: str, thought: bool = False) -> None:
        kind = "agent_thought_chunk" if thought else "agent_message_chunk"
        await self._update(s, {"sessionUpdate": kind, "content": {"type": "text", "text": text}})

    async def close(self) -> None:
        for s in self.sessions.values():
            if s.task and not s.task.done():
                s.task.cancel()
        if self.c is not None:
            await self.c.aclose()
