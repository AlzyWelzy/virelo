# SPDX-License-Identifier: AGPL-3.0-or-later
"""Virelo as an MCP server: `/api/mcp` (Streamable HTTP, official `mcp` Python SDK).

Authentication is a Virelo API key (`Authorization: Bearer vk_...`). Session cookies are not accepted here,
so a web page cannot drive the endpoint with a signed-in browser. Every tool runs as the key's user through
the same code as the REST API, so workspace roles, quotas and row-level security apply unchanged: a key
only ever sees the workspaces its user belongs to.

The server is stateless (each POST is self-contained), which works with several API processes behind one
proxy and needs no sticky sessions.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar

from fastapi import FastAPI, HTTPException
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import select
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from virelo import __version__
from virelo.api.deps import Principal, load_principal, rate_limit

log = logging.getLogger("virelo.mcp")

PATH = "/api/mcp"
STATE_KEY = "virelo_principal"
CALLS_PER_MINUTE = 240
MAX_ASSET_BYTES = 50 * 1024**2
TEXT_MIMES = ("text/", "application/json", "application/xml", "application/javascript")

INSTRUCTIONS = """Virelo is a self-hosted AI workspace. Tools act as the API key's user and only see the
workspaces that user belongs to. Most tools take an optional workspace_id; without it they use the user's
first workspace (see list_workspaces). Long-running work is a job: submit_job returns an id to poll with
job_status. search_knowledge returns passages with citations; quote them rather than paraphrasing facts."""

T = TypeVar("T")


# ---------------------------------------------------------------------------- helpers


async def _principal(ctx: Context) -> Principal:
    """The API-key principal that ApiKeyAuth put in the request scope.

    There is deliberately no fallback to `load_principal`: that would also accept a browser session cookie,
    and this endpoint must only ever act for an API key.
    """
    req = ctx.request_context.request
    state = (getattr(req, "scope", None) or {}).get("state") or {}
    p = state.get(STATE_KEY)
    if not isinstance(p, Principal) or not p.via_api_key:
        raise ToolError("Not authenticated. Send a Virelo API key as 'Authorization: Bearer vk_...'.")
    return p


def _uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value).strip())
    except ValueError as e:
        raise ToolError(f"{what} must be a UUID.") from e


async def _workspace(p: Principal, workspace_id: str | None) -> uuid.UUID:
    from virelo.api.routers.workspaces import my_role
    from virelo.db import db_session
    from virelo.db.models import WorkspaceMember

    async with db_session(p.user.id) as s:
        if workspace_id:
            ws = _uuid(workspace_id, "workspace_id")
            await my_role(s, ws, p.user.id)  # 404 for workspaces the user is not in
            return ws
        first = await s.scalar(
            select(WorkspaceMember.workspace_id)
            .where(WorkspaceMember.user_id == p.user.id)
            .order_by(WorkspaceMember.created_at)
            .limit(1)
        )
    if first is None:
        raise ToolError("This account has no workspace yet.")
    return first


def _detail(e: HTTPException) -> str:
    d = e.detail
    if isinstance(d, dict):
        return str(d.get("message") or d.get("code") or d)
    return str(d)


def tool_errors[T](fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
    """Turn API errors (404, 403, 429, ...) into MCP tool errors with the same message."""

    @functools.wraps(fn)
    async def wrapper(*a: Any, **kw: Any) -> T:
        try:
            return await fn(*a, **kw)
        except HTTPException as e:
            raise ToolError(_detail(e)) from e
        except ToolError:
            raise
        except Exception as e:
            # Never hand internal details (SQL, stack traces, host names) to the client.
            log.exception("MCP tool %s failed", fn.__name__)
            raise ToolError("Internal error while running this tool.") from e

    return wrapper


# ---------------------------------------------------------------------------- tools


def build_server() -> MCPServer:
    server: MCPServer = MCPServer(
        "Virelo",
        title="Virelo",
        instructions=INSTRUCTIONS,
        version=__version__,
        website_url=None,
    )

    @server.tool()
    @tool_errors
    async def list_workspaces(ctx: Context) -> list[dict[str, Any]]:
        """List the workspaces this API key's user belongs to, with their role in each."""
        from virelo.api.routers.workspaces import list_workspaces as _list

        return await _list(p=await _principal(ctx))

    @server.tool()
    @tool_errors
    async def search_knowledge(
        query: str,
        ctx: Context,
        workspace_id: str | None = None,
        collection_ids: list[str] | None = None,
        k: int = 8,
    ) -> dict[str, Any]:
        """Search the workspace knowledge base (hybrid semantic + keyword search, reranked).

        Returns passages with a citation, score and source URL. Use the citation when quoting.

        Args:
            query: What to look for, in natural language.
            workspace_id: Workspace to search (default: the user's first workspace).
            collection_ids: Restrict to these knowledge collections.
            k: Number of passages to return (1-50).
        """
        from virelo.api.routers.knowledge import SearchIn, search_endpoint

        p = await _principal(ctx)
        ws = await _workspace(p, workspace_id)
        cols = [_uuid(c, "collection_ids") for c in collection_ids] if collection_ids else None
        res = await search_endpoint(ws, SearchIn(query=query, collection_ids=cols, k=max(1, min(k, 50))), p)
        return {"workspace_id": str(ws), **res}

    @server.tool()
    @tool_errors
    async def list_assets(
        ctx: Context,
        workspace_id: str | None = None,
        kind: str | None = None,
        query: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """List files (uploaded or generated) in a workspace, newest first.

        Args:
            workspace_id: Workspace (default: the user's first workspace).
            kind: Filter: image, video, audio, document or file.
            query: Only files whose name contains this text.
            limit: Maximum number of results (1-200).
        """
        from virelo.api.routers.assets import list_assets as _list

        p = await _principal(ctx)
        ws = await _workspace(p, workspace_id)
        return await _list(ws, kind=kind, q=query, limit=max(1, min(limit, 200)), before=None, p=p)

    @server.tool()
    @tool_errors
    async def get_asset_text(asset_id: str, ctx: Context, max_chars: int = 20000) -> dict[str, Any]:
        """Extract the readable text of a document asset (PDF, DOCX, PPTX, XLSX, HTML, Markdown, text...).

        Args:
            asset_id: The asset's id (see list_assets).
            max_chars: Truncate the text to this many characters (up to 200000).
        """
        from virelo.db import db_session
        from virelo.db.models import Asset
        from virelo.knowledge.parse import UnsupportedDocument, parse
        from virelo.services import storage

        p = await _principal(ctx)
        aid = _uuid(asset_id, "asset_id")
        async with db_session(p.user.id) as s:
            a = await s.get(Asset, aid)  # RLS: assets of other workspaces look missing
            if a is None:
                raise ToolError("Asset not found.")
            key, mime, name, size = a.storage_key, a.mime, a.name, a.size_bytes
        if size > MAX_ASSET_BYTES:
            raise ToolError("This file is too large to extract text from here (limit 50 MB).")
        data = await storage.get_bytes(key, max_bytes=MAX_ASSET_BYTES)
        if mime.startswith(TEXT_MIMES) and mime != "text/html":
            text = data.decode("utf-8", errors="replace")
        else:
            try:
                sections = await asyncio.to_thread(parse, data, mime, name)
            except UnsupportedDocument as e:
                raise ToolError(f"Cannot extract text from {mime}: {e}") from e
            text = "\n\n".join(getattr(sec, "text", str(sec)) for sec in sections)
        limit = max(100, min(max_chars, 200_000))
        return {
            "asset_id": str(aid),
            "name": name,
            "mime": mime,
            "chars": len(text),
            "truncated": len(text) > limit,
            "text": text[:limit],
        }

    @server.tool()
    @tool_errors
    async def chat(
        message: str,
        ctx: Context,
        workspace_id: str | None = None,
        conversation_id: str | None = None,
        wait_seconds: int = 180,
    ) -> dict[str, Any]:
        """Ask Virelo's assistant one question (a single turn, run durably on the server).

        Starts a new conversation unless conversation_id is given. Waits up to wait_seconds for the answer;
        if the run is still going, returns its run_id and status "running" (the answer will appear in the
        conversation when it finishes).

        Args:
            message: The message to send.
            workspace_id: Workspace for a new conversation (default: the user's first workspace).
            conversation_id: Continue this conversation instead of starting a new one.
            wait_seconds: How long to wait for the answer (5-600).
        """
        from virelo.api.routers import chat as chat_api
        from virelo.db import db_session
        from virelo.db.models import Message, Run

        p = await _principal(ctx)
        if conversation_id:
            conv = _uuid(conversation_id, "conversation_id")
        else:
            ws = await _workspace(p, workspace_id)
            title = " ".join(message.split())[:80] or "MCP conversation"
            conv = uuid.UUID(
                (await chat_api.create_conversation(ws, chat_api.ConversationIn(title=title), p))["id"]
            )
        sent = await chat_api.send_message(conv, chat_api.MessageIn(content=message), p)
        run_id = uuid.UUID(sent["run"]["id"])
        deadline = time.monotonic() + max(5, min(wait_seconds, 600))
        status, error = "queued", ""
        while time.monotonic() < deadline:
            async with db_session(p.user.id) as s:
                r = await s.get(Run, run_id)
                status, error = r.status.value, r.error
            if status not in ("queued", "running"):
                break
            with contextlib.suppress(Exception):
                await ctx.report_progress(min(0.95, 1 - (deadline - time.monotonic()) / max(wait_seconds, 5)))
            await asyncio.sleep(1.0)
        answer = ""
        if status == "succeeded":
            async with db_session(p.user.id) as s:
                answer = (
                    await s.scalar(
                        select(Message.content)
                        .where(Message.run_id == run_id, Message.role == "assistant")
                        .limit(1)
                    )
                ) or ""
        return {
            "conversation_id": str(conv),
            "run_id": str(run_id),
            "status": status,
            "answer": answer,
            "error": error,
        }

    @server.tool()
    @tool_errors
    async def list_job_kinds(ctx: Context) -> list[dict[str, Any]]:
        """List the kinds of background job this installation can run, with their input JSON schema."""
        from virelo.api.routers.jobs import kinds

        return await kinds(p=await _principal(ctx))

    @server.tool()
    @tool_errors
    async def submit_job(
        kind: str,
        ctx: Context,
        input: dict | None = None,
        workspace_id: str | None = None,
        priority: int = 3,
    ) -> dict[str, Any]:
        """Start a long-running background job (indexing, media generation, ...). Returns the job with its id.

        Args:
            kind: Job kind, e.g. "knowledge.ingest" (see list_job_kinds).
            input: The job input, matching the kind's input schema.
            workspace_id: Workspace (default: the user's first workspace).
            priority: 3 (normal) to 5 (lowest); 1-2 are reserved for administrators.
        """
        from virelo.api.routers.jobs import JobIn, submit

        p = await _principal(ctx)
        ws = await _workspace(p, workspace_id)
        return await submit(ws, JobIn(kind=kind, input=input or {}, priority=max(1, min(priority, 5))), p)

    @server.tool()
    @tool_errors
    async def job_status(job_id: str, ctx: Context) -> dict[str, Any]:
        """Get a job's status, progress (0-1), output and error.

        Args:
            job_id: The id returned by submit_job (or any job id in the user's workspaces).
        """
        from virelo.api.routers.jobs import get_job

        return await get_job(_uuid(job_id, "job_id"), p=await _principal(ctx))

    return server


# ---------------------------------------------------------------------------- HTTP endpoint


def _unauthorized(message: str, status: int = 401) -> JSONResponse:
    return JSONResponse(
        {"detail": message},
        status_code=status,
        headers={"WWW-Authenticate": 'Bearer realm="virelo", error="invalid_token"'}
        if status == 401
        else None,
    )


class ApiKeyAuth:
    """ASGI wrapper: only `Authorization: Bearer vk_...` gets through; the principal goes in scope state."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        if not request.headers.get("authorization", "").startswith("Bearer vk_"):
            await _unauthorized("A Virelo API key is required: 'Authorization: Bearer vk_...'.")(
                scope, receive, send
            )
            return
        p = await load_principal(request)
        if p is None:
            await _unauthorized("This API key is not valid (revoked, or the account is not active).")(
                scope, receive, send
            )
            return
        try:
            await rate_limit(f"mcp:{p.user.id}", CALLS_PER_MINUTE, 60)
        except HTTPException as e:
            await _unauthorized(str(e.detail), e.status_code)(scope, receive, send)
            return
        scope.setdefault("state", {})[STATE_KEY] = p
        await self.app(scope, receive, send)


def mount(app: FastAPI) -> MCPServer:
    """Serve the MCP endpoint at /api/mcp and run its session manager for the app's lifetime."""
    server = build_server()
    server.streamable_http_app(
        streamable_http_path=PATH,
        stateless_http=True,
        # Bearer-key auth already defeats DNS rebinding (a browser cannot attach the key); the Host header
        # behind Traefik is the public host name, which this check would otherwise have to be told about.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    manager = server.session_manager
    app.router.routes.append(Route(PATH, endpoint=ApiKeyAuth(StreamableHTTPASGIApp(manager))))

    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a: Any):
        async with manager.run(), previous(a) as state:
            yield state

    app.router.lifespan_context = lifespan
    return server
