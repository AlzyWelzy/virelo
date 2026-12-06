# SPDX-License-Identifier: AGPL-3.0-or-later
"""Conversations and agent runs.

Sending a message creates a Run and starts a durable `ChatTurn` workflow. The browser follows progress over
Server-Sent Events, which can resume from the last event id after a disconnect. Results are written to the
database by the workflow, so nothing is lost if the browser or the API restarts mid-answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from temporalio.client import WorkflowExecutionStatus

from virelo.agents.attachment_tools import MAX_ATTACHMENTS, AttachmentError, attachment_parts
from virelo.api.deps import Principal, current_principal
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.config import get_settings
from virelo.db import db_session, xact_lock
from virelo.db.models import Conversation, Message, Run, RunStatus
from virelo.services.quotas import effective_quotas, tokens_used_24h
from virelo.temporal_client import get_client

router = APIRouter(tags=["chat"])

ACTIVE = (RunStatus.queued, RunStatus.running)


def conv_out(c: Conversation) -> dict:
    return {
        "id": str(c.id),
        "workspace_id": str(c.workspace_id),
        "title": c.title,
        "created_at": c.created_at.isoformat(),
        "updated_at": c.updated_at.isoformat(),
    }


def msg_out(m: Message) -> dict:
    return {
        "id": str(m.id),
        "role": m.role,
        "content": m.content,
        "parts": m.parts,
        "run_id": str(m.run_id) if m.run_id else None,
        "created_by": str(m.created_by) if m.created_by else None,
        "created_at": m.created_at.isoformat(),
    }


def run_out(r: Run) -> dict:
    return {
        "id": str(r.id),
        "conversation_id": str(r.conversation_id) if r.conversation_id else None,
        "status": r.status.value,
        "model": r.model,
        "usage": r.usage,
        "error": r.error,
        "created_at": r.created_at.isoformat(),
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
    }


# ---------------------------------------------------------------------------- conversations


@router.get("/workspaces/{ws_id}/conversations")
async def list_conversations(
    ws_id: uuid.UUID, limit: int = Query(100, ge=1, le=500), p: Principal = Depends(current_principal)
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.scalars(
                select(Conversation)
                .where(Conversation.workspace_id == ws_id)
                .order_by(Conversation.updated_at.desc())
                .limit(limit)
            )
        ).all()
    return [conv_out(c) for c in rows]


class ConversationIn(BaseModel):
    title: str = Field(default="New conversation", max_length=300)


@router.post("/workspaces/{ws_id}/conversations", status_code=201)
async def create_conversation(
    ws_id: uuid.UUID, body: ConversationIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't start conversations.")
        c = Conversation(
            workspace_id=ws_id, title=body.title.strip() or "New conversation", created_by=p.user.id
        )
        s.add(c)
        await s.flush()
        await s.refresh(c)
    return conv_out(c)


async def _get_conv(s, conv_id: uuid.UUID) -> Conversation:
    c = await s.get(Conversation, conv_id)
    if not c:
        raise HTTPException(404, "Conversation not found")
    return c


@router.get("/conversations/{conv_id}")
async def get_conversation(conv_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        c = await _get_conv(s, conv_id)
        msgs = (
            await s.scalars(select(Message).where(Message.conversation_id == conv_id).order_by(Message.seq))
        ).all()
        active = (
            await s.scalars(select(Run).where(Run.conversation_id == conv_id, Run.status.in_(ACTIVE)))
        ).all()
        failed = (
            await s.scalars(
                select(Run).where(
                    Run.conversation_id == conv_id, Run.status.in_([RunStatus.failed, RunStatus.cancelled])
                )
            )
        ).all()
    return {
        **conv_out(c),
        "messages": [msg_out(m) for m in msgs],
        "active_runs": [run_out(r) for r in active],
        "failed_runs": [run_out(r) for r in failed],
    }


@router.patch("/conversations/{conv_id}")
async def rename_conversation(
    conv_id: uuid.UUID, body: ConversationIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        c = await _get_conv(s, conv_id)
        if await my_role(s, c.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Not allowed.")
        c.title = body.title.strip() or c.title
    return conv_out(c)


@router.delete("/conversations/{conv_id}", status_code=204)
async def delete_conversation(conv_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    from virelo.db.models_coding import CodeSession

    async with db_session(p.user.id) as s:
        c = await _get_conv(s, conv_id)
        if await my_role(s, c.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Not allowed.")
        if await s.scalar(select(CodeSession.id).where(CodeSession.conversation_id == conv_id)):
            # Deleting only the conversation would leave the session's worktree and branch behind.
            raise HTTPException(409, "This conversation is a coding session: delete the session instead.")
        await s.delete(c)


# ---------------------------------------------------------------------------- runs


def not_blank(v: str | None) -> str | None:
    if v is not None and not v.strip():
        raise ValueError("Write a message first: it is empty or only spaces.")
    return v


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    # Files uploaded to the workspace first (assets); the agent reads them with read_attachment.
    attachments: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_ATTACHMENTS)

    _not_blank = field_validator("content")(not_blank)


async def lock_turns(s, conv_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Serialize starting turns (until the transaction ends) per user and per conversation, so two requests at
    once (a double click, two tabs, two members) cannot both pass the "no answer in progress" and the
    concurrent-runs checks and start two runs. The user lock is always taken first: no deadlock."""
    await xact_lock(s, f"turn-user:{user_id}")
    await xact_lock(s, f"turn-conv:{conv_id}")


async def _admit(s, p: Principal) -> None:
    """Resource admission: concurrent runs and daily token budget per user (admin-configurable)."""
    q = await effective_quotas(s, p.user)
    max_active = int(q.get("max_concurrent_runs", 3))
    active = await s.scalar(
        select(func.count()).select_from(Run).where(Run.created_by == p.user.id, Run.status.in_(ACTIVE))
    )
    if active >= max_active:
        raise HTTPException(429, f"You already have {active} answers in progress. Wait for one to finish.")
    if daily := q.get("daily_tokens"):
        since = datetime.now(UTC) - timedelta(days=1)
        used = await s.scalar(
            select(
                func.coalesce(
                    func.sum(
                        func.coalesce(Run.usage["input_tokens"].as_integer(), 0)
                        + func.coalesce(Run.usage["output_tokens"].as_integer(), 0)
                    ),
                    0,
                )
            ).where(Run.created_by == p.user.id, Run.created_at > since)
        )
        # Evaluations and benchmarks spend the same allowance (usage records without a chat run).
        used += await tokens_used_24h(p.user.id, jobs_only=True)
        if used >= int(daily):
            raise HTTPException(429, "Your daily token allowance on this installation is used up.")


async def _model_for_turn(s, c: Conversation, p: Principal):
    """The model this turn uses (docs/EXTERNAL_PROVIDERS.md); the local model unless the conversation, its agent
    or the workspace chose an external one. An explicit choice that is not usable now is refused clearly, and
    nothing goes to an external model before the user acknowledged once that messages then leave the server."""
    from virelo.byok.errors import ExternalModelUnavailable
    from virelo.byok.service import effective_for_conversation, has_acknowledged

    try:
        choice = await effective_for_conversation(s, c)
    except ExternalModelUnavailable as e:
        raise HTTPException(
            409,
            {
                "code": "external_model_unavailable",
                "message": f"{e} Choose another model for this conversation, for example the local model.",
            },
        ) from e
    if choice.external and not await has_acknowledged(s, p.user.id):
        raise HTTPException(
            409,
            {
                "code": "external_ai_ack_required",
                "message": f"This conversation uses {choice.label}, an external model: your messages, the "
                "conversation history and tool results are sent to that provider. Confirm once that you "
                "understand this, then send again.",
            },
        )
    return choice


@router.post("/conversations/{conv_id}/messages", status_code=201)
async def send_message(
    conv_id: uuid.UUID, body: MessageIn, p: Principal = Depends(current_principal)
) -> dict:
    from virelo.workflows.activities import ChatTurnInput
    from virelo.workflows.definitions import ChatTurnWorkflow

    st = get_settings()
    async with db_session(p.user.id) as s:
        c = await _get_conv(s, conv_id)
        if await my_role(s, c.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't send messages.")
        await lock_turns(s, conv_id, p.user.id)
        if await s.scalar(
            select(func.count())
            .select_from(Run)
            .where(Run.conversation_id == conv_id, Run.status.in_(ACTIVE))
        ):
            raise HTTPException(
                409, "Wait for the current answer to finish (or stop it) before sending another message."
            )
        try:
            parts = await attachment_parts(s, c.workspace_id, body.attachments)
        except AttachmentError as e:
            raise HTTPException(422, str(e)) from e
        await _admit(s, p)
        choice = await _model_for_turn(s, c, p)
        run = Run(
            workspace_id=c.workspace_id,
            conversation_id=c.id,
            kind="chat",
            created_by=p.user.id,
            model=choice.usage_label or st.llm_model,
        )
        s.add(run)
        await s.flush()
        run.workflow_id = f"chat-{run.id}"
        m = Message(
            workspace_id=c.workspace_id,
            conversation_id=c.id,
            role="user",
            content=body.content,
            parts=parts,
            run_id=run.id,
            created_by=p.user.id,
        )
        s.add(m)
        c.updated_at = func.now()
        await s.flush()
        await s.refresh(m)
        await s.refresh(run)
    client = await get_client()
    try:
        await client.start_workflow(
            ChatTurnWorkflow.run,
            ChatTurnInput(
                run_id=str(run.id),
                workspace_id=str(c.workspace_id),
                conversation_id=str(c.id),
                user_id=str(p.user.id),
                model=choice.ref,
                model_usage=choice.usage_label if choice.external else "",
            ),
            id=run.workflow_id,
            task_queue=st.temporal_task_queue,
        )
    except Exception as e:
        async with db_session(p.user.id) as s:
            r = await s.get(Run, run.id)
            r.status, r.error, r.finished_at = RunStatus.failed, f"Could not start: {e}", func.now()
        raise HTTPException(503, "The job system is unavailable right now; try again shortly.") from e
    return {"message": msg_out(m), "run": run_out(run)}


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        r = await s.get(Run, run_id)
        if not r:
            raise HTTPException(404, "Run not found")
    return run_out(r)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        r = await s.get(Run, run_id)
        if not r:
            raise HTTPException(404, "Run not found")
        if await my_role(s, r.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Not allowed.")
    if r.status in ACTIVE:
        client = await get_client()
        handle = client.get_workflow_handle(r.workflow_id)
        try:
            await handle.cancel()
            # A workflow that already ended (it cannot record the stop itself any more) leaves the run to us.
            closed = (await handle.describe()).status != WorkflowExecutionStatus.RUNNING
        except Exception:
            closed = True
        if closed:
            async with db_session(p.user.id) as s:
                rr = await s.get(Run, run_id, with_for_update=True)
                if rr is not None and rr.status in ACTIVE:
                    rr.status, rr.error, rr.finished_at = RunStatus.cancelled, "Cancelled", func.now()
    return {"ok": True}


# ---------------------------------------------------------------------------- live events (SSE)


def _event_json(ev) -> dict | None:
    from pydantic_ai.messages import (
        DeferredToolRequestsEvent,
        FunctionToolCallEvent,
        FunctionToolResultEvent,
        PartDeltaEvent,
        PartStartEvent,
        TextPart,
        TextPartDelta,
        ThinkingPart,
        ThinkingPartDelta,
    )
    from pydantic_ai.run import AgentRunResultEvent

    if isinstance(ev, PartStartEvent):
        if isinstance(ev.part, TextPart) and ev.part.content:
            return {"type": "text", "delta": ev.part.content}
        if isinstance(ev.part, ThinkingPart) and ev.part.content:
            return {"type": "thinking", "delta": ev.part.content}
    elif isinstance(ev, PartDeltaEvent):
        if isinstance(ev.delta, TextPartDelta) and ev.delta.content_delta:
            return {"type": "text", "delta": ev.delta.content_delta}
        if isinstance(ev.delta, ThinkingPartDelta) and ev.delta.content_delta:
            return {"type": "thinking", "delta": ev.delta.content_delta}
    elif isinstance(ev, FunctionToolCallEvent):
        part = ev.part
        return {
            "type": "tool_call",
            "id": part.tool_call_id,
            "name": part.tool_name,
            "args": part.args_as_dict(),
        }
    elif isinstance(ev, FunctionToolResultEvent):
        res = getattr(ev, "result", None) or getattr(ev, "part", None)
        content = (
            res.model_response_str()
            if hasattr(res, "model_response_str")
            else str(getattr(res, "content", ""))
        )
        return {
            "type": "tool_result",
            "id": getattr(res, "tool_call_id", ""),
            "name": getattr(res, "tool_name", ""),
            "content": content[:4000],
        }
    elif isinstance(ev, DeferredToolRequestsEvent):
        # A custom agent's tool call waits for a person; the UI loads /api/runs/{id}/approvals.
        return {"type": "approval_required", "tools": [c.tool_name for c in ev.requests.approvals]}
    elif isinstance(ev, AgentRunResultEvent):
        return {"type": "model_done"}
    return None


def _sse(data: dict, event_id: int | None = None) -> bytes:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}data: {json.dumps(data, default=str)}\n\n".encode()


@router.get("/runs/{run_id}/events")
async def run_events(
    run_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> StreamingResponse:
    from virelo.agents.chat import durability

    async with db_session(p.user.id) as s:
        r = await s.get(Run, run_id)
        if not r:
            raise HTTPException(404, "Run not found")
    last = request.headers.get("last-event-id") or request.query_params.get("from")
    from_offset = int(last) + 1 if last and last.isdigit() else 0

    async def final_status() -> dict:
        for _ in range(40):  # the workflow saves the result right after the model finishes
            async with db_session(p.user.id) as s:
                rr = await s.get(Run, run_id)
            if rr.status not in ACTIVE:
                return {"type": "done", "run": run_out(rr)}
            await asyncio.sleep(0.5)
        return {"type": "done", "run": run_out(rr)}

    async def gen() -> AsyncIterator[bytes]:
        if r.status not in ACTIVE:
            yield _sse({"type": "done", "run": run_out(r)})
            return
        client = await get_client()
        handle = client.get_workflow_handle(r.workflow_id)
        events = durability.stream_agent_events(client, handle, from_offset=from_offset)
        it = events.__aiter__()
        pending: asyncio.Task | None = None
        try:
            while True:
                if await request.is_disconnected():
                    return
                if pending is None:
                    pending = asyncio.ensure_future(it.__anext__())
                done, _ = await asyncio.wait({pending}, timeout=15)
                if not done:
                    # keep-alive; also stop following if the workflow ended without a terminal event
                    desc = await handle.describe()
                    if desc.status != WorkflowExecutionStatus.RUNNING:
                        break
                    yield b": keep-alive\n\n"
                    continue
                task, pending = pending, None
                try:
                    ev = task.result()
                except StopAsyncIteration:
                    break
                except Exception as e:  # stream unavailable: fall back to polling the database
                    yield _sse({"type": "notice", "message": f"live stream interrupted ({type(e).__name__})"})
                    break
                data = _event_json(ev)
                if data:
                    yield _sse(data, getattr(events, "offset", None))
        finally:
            if pending:
                pending.cancel()
            with contextlib.suppress(Exception):
                await events.aclose()
        yield _sse(await final_status())

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
