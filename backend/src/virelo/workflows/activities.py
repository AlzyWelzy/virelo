# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal activities: all database and network side effects of workflows live here."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, update
from temporalio import activity
from temporalio.exceptions import ApplicationError

from virelo.agents.attachment_tools import attachment_note
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Conversation, EmailOutbox, Message, Run, RunStatus
from virelo.services import email as email_service
from virelo.services.events import emit_event

log = logging.getLogger(__name__)

# Context length assumed when the model server does not report one (llama.cpp's CPU default is 8192 tokens).
DEFAULT_CONTEXT_TOKENS = 8192
_context_tokens: int | None = None


async def model_context_tokens() -> int:
    """The local model's context length in tokens, as the model server reports it; cached. vLLM reports
    `max_model_len`; llama.cpp (CPU mode) reports `meta.n_ctx`, the context it was started with
    (VIRELO_LLM_MAX_LEN)."""
    global _context_tokens
    if _context_tokens is None:
        import httpx

        found = 0
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(get_settings().llm_base_url.rstrip("/") + "/models")
            for m in r.json().get("data") or []:
                if not isinstance(m, dict):
                    continue
                meta = m.get("meta") if isinstance(m.get("meta"), dict) else {}
                for n in (m.get("max_model_len"), meta.get("n_ctx")):
                    if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                        found = max(found, n)
        except Exception as e:  # model server starting or unreachable: assume the small default this time
            log.info("could not read the model's context length: %s", e)
            return DEFAULT_CONTEXT_TOKENS
        _context_tokens = found or DEFAULT_CONTEXT_TOKENS
    return _context_tokens


def storable(value: Any, depth: int = 0) -> Any:
    """`value` without NUL characters, which Postgres text and jsonb refuse. A tool result read from a binary
    file or web page can contain one; storing the turn then failed and left the run "running" for ever."""
    if isinstance(value, str):
        return value.replace("\x00", "\ufffd") if "\x00" in value else value
    if depth > 60:
        return value
    if isinstance(value, dict):
        return {storable(k, depth + 1): storable(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [storable(v, depth + 1) for v in value]
    return value


def fit_history(prior: list[list[Any]], max_chars: int) -> list[Any]:
    """The most recent earlier turns that fit in `max_chars` (their JSON size, a conservative stand-in for
    tokens), oldest first. Whole turns only, so a tool call is never separated from its result. Without this a
    long conversation eventually exceeds the model's context and every further message fails."""
    kept: list[list[Any]] = []
    used = 0
    for msgs in reversed(prior):
        size = len(json.dumps(msgs or [], default=str))  # ensure_ascii: CJK and emoji count 6-12 each
        if used + size > max_chars:
            break
        kept.append(msgs or [])
        used += size
    return [m for msgs in reversed(kept) for m in msgs]


@dataclass
class ChatTurnInput:
    run_id: str
    workspace_id: str
    conversation_id: str
    user_id: str
    # An external model chosen for this turn (docs/EXTERNAL_PROVIDERS.md): its model ref
    # (`byok:<kind>:<provider id>:<model>`, never a key) and usage label. Empty: the local model.
    model: str = ""
    model_usage: str = ""


@dataclass
class TurnContext:
    prompt: str
    history: list[Any]
    first_turn: bool
    # Code project attached to the conversation (see db/models_coding.py); empty when none.
    project_id: str = ""
    project_name: str = ""
    # The coding session the conversation belongs to (its worktree is where the coding tools work), or "".
    session_id: str = ""


@dataclass
class TurnResult:
    run_id: str
    user_id: str
    output: str
    new_messages: list[Any]
    parts: list[dict[str, Any]]
    usage: dict[str, Any]
    title_hint: str = ""


@dataclass
class RunFailure:
    run_id: str
    user_id: str
    status: str
    error: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@activity.defn
async def load_chat_turn(inp: ChatTurnInput) -> TurnContext:
    uid = uuid.UUID(inp.user_id)
    async with db_session(uid) as s:
        run = await s.get(Run, uuid.UUID(inp.run_id))
        if run is None:
            raise ApplicationError("run not found or not accessible", non_retryable=True)
        row = (
            await s.execute(
                select(Message.content, Message.parts)
                .where(Message.run_id == run.id, Message.role == "user")
                .limit(1)
            )
        ).first()
        # Files attached to the message are listed for the agent, which reads them with read_attachment.
        prompt = (row[0] + attachment_note(row[1])) if row else ""
        prior = (
            await s.scalars(
                select(Run.model_messages)
                .where(
                    Run.conversation_id == run.conversation_id,
                    Run.status == RunStatus.succeeded,
                    Run.id != run.id,
                )
                .order_by(Run.created_at)
            )
        ).all()
        await s.execute(
            update(Run)
            .where(Run.id == run.id, Run.status == RunStatus.queued)
            .values(status=RunStatus.running, started_at=func.now())
        )
        project_id, project_name, session_id = await _attached_project(s, run.conversation_id)
    # About half of the context for earlier turns (their JSON, with non-ASCII escaped, has at least ~4
    # characters per token for prose); the rest is for the instructions, tools, this message and the answer.
    history = fit_history(list(prior), 2 * await model_context_tokens())
    if session_id:
        # A restore point before the agent changes anything (best effort, and unchanged states are not repeated).
        from virelo.services.coding_sessions import auto_checkpoint

        await auto_checkpoint(uid, run.conversation_id, f"Before: {_one_line(prompt)}")
    return TurnContext(
        prompt=prompt or "",
        history=history,
        first_turn=not prior,
        project_id=project_id,
        project_name=project_name,
        session_id=session_id,
    )


def _one_line(text: str | None, n: int = 80) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


async def _attached_project(s, conversation_id) -> tuple[str, str, str]:
    from virelo.db.models_coding import CodeConversationLink, CodeProject, CodeSession

    if conversation_id is None:
        return "", "", ""
    link = await s.get(CodeConversationLink, conversation_id)
    proj = await s.get(CodeProject, link.project_id) if link else None
    if proj is None:
        return "", "", ""
    cs = await s.scalar(select(CodeSession).where(CodeSession.conversation_id == conversation_id))
    if cs is None:
        return str(proj.id), proj.name, ""
    name = f'{proj.name} — coding session "{cs.title}" on its own branch {cs.branch} (from {cs.base_branch})'
    return str(proj.id), name, str(cs.id)


@activity.defn
async def save_chat_turn(res: TurnResult) -> None:
    async with db_session(uuid.UUID(res.user_id)) as s:
        run = await s.get(Run, uuid.UUID(res.run_id), with_for_update=True)
        if run is None:
            raise ApplicationError("run vanished", non_retryable=True)
        if run.status == RunStatus.succeeded:  # idempotent on activity retry
            return
        s.add(
            Message(
                workspace_id=run.workspace_id,
                conversation_id=run.conversation_id,
                role="assistant",
                content=storable(res.output),
                parts=storable(res.parts),
                run_id=run.id,
            )
        )
        run.status = RunStatus.succeeded
        run.model_messages = storable(res.new_messages)
        run.usage = res.usage
        run.finished_at = func.now()
        conv = await s.get(Conversation, run.conversation_id)
        if conv is not None:
            conv.updated_at = func.now()
            if res.title_hint and conv.title == "New conversation":
                conv.title = res.title_hint
        ws_id = run.workspace_id
        conv_id = run.conversation_id
        event = {**_run_event(run, "succeeded"), "output": storable(res.output[:16000])}
    await emit_event(ws_id, "run.succeeded", event)
    from virelo.services.coding_sessions import auto_checkpoint

    await auto_checkpoint(uuid.UUID(res.user_id), conv_id, "After the agent's turn")
    # Usage is recorded for local quotas and the admin dashboard only; it never leaves the server. Tokens of
    # external models are recorded under their own label (`ext:<kind>:<model>`), the rest under the local model.
    from virelo.byok.catalog import split_usage
    from virelo.services.assets import record_usage

    tokens = int(res.usage.get("input_tokens") or 0) + int(res.usage.get("output_tokens") or 0)
    rows = split_usage(tokens, res.usage.get("by_model"), get_settings().llm_model)
    async with db_session(is_admin=True) as s:
        for model, quantity in rows:
            await record_usage(
                s,
                workspace_id=ws_id,
                user_id=uuid.UUID(res.user_id),
                kind="llm_tokens",
                quantity=quantity,
                unit="tokens",
                model=model,
                run_id=uuid.UUID(res.run_id),
            )


@activity.defn
async def fail_run(f: RunFailure) -> None:
    async with db_session(uuid.UUID(f.user_id)) as s:
        changed = (
            await s.execute(
                update(Run)
                .where(Run.id == uuid.UUID(f.run_id), Run.status.in_([RunStatus.queued, RunStatus.running]))
                .values(status=RunStatus(f.status), error=storable(f.error[:4000]), finished_at=func.now())
                .returning(Run.workspace_id, Run.conversation_id, Run.created_by)
            )
        ).first()
    if changed is not None:  # only the transition emits, so an activity retry does not emit twice
        ws_id, conv_id, by = changed
        await emit_event(
            ws_id,
            f"run.{f.status}",
            {
                "run_id": f.run_id,
                "conversation_id": str(conv_id) if conv_id else None,
                "status": f.status,
                "error": f.error[:2000],
                "created_by": str(by) if by else None,
            },
        )


def _run_event(run: Run, status: str) -> dict[str, Any]:
    return {
        "run_id": str(run.id),
        "conversation_id": str(run.conversation_id) if run.conversation_id else None,
        "status": status,
        "usage": dict(run.usage or {}),
        "created_by": str(run.created_by) if run.created_by else None,
    }


# ---------------------------------------------------------------------------- email


@activity.defn
async def deliver_email(outbox_id: str) -> str:
    async with db_session(is_admin=True) as s:
        row = await s.get(EmailOutbox, uuid.UUID(outbox_id), with_for_update=True)
        if row is None or row.status == "sent":
            return "skipped"
        cfg, secret = await email_service.load_config(s)
        to, subject, body = row.to_address, row.subject, row.body_text
        row.attempts += 1
    try:
        provider = await email_service.deliver(cfg, secret, to, subject, body)
    except email_service.EmailNotConfigured:
        async with db_session(is_admin=True) as s:
            await s.execute(
                update(EmailOutbox)
                .where(EmailOutbox.id == uuid.UUID(outbox_id))
                .values(status="not_configured", error="No email provider configured")
            )
        return "not_configured"
    except Exception as e:  # recorded, then retried by Temporal unless the failure is permanent
        async with db_session(is_admin=True) as s:
            await s.execute(
                update(EmailOutbox)
                .where(EmailOutbox.id == uuid.UUID(outbox_id))
                .values(status="failed", error=f"{type(e).__name__}: {e}"[:2000])
            )
        if email_service.is_permanent(e):
            raise ApplicationError(f"permanent delivery failure: {e}", non_retryable=True) from e
        raise
    async with db_session(is_admin=True) as s:
        await s.execute(
            update(EmailOutbox)
            .where(EmailOutbox.id == uuid.UUID(outbox_id))
            .values(status="sent", provider=provider, error="", sent_at=func.now())
        )
    return "sent"


ALL_ACTIVITIES = [load_chat_turn, save_chat_turn, fail_run, deliver_email]
