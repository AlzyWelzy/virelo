# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workspace experience: the home dashboard, the signed-in user's usage against local quotas, onboarding,
search across a workspace, retrying or editing the last chat message, and invitations by email.

Every query runs with the caller's row-level security (db_session(user_id)), so a workspace the caller is not a
member of is invisible: its endpoints answer 404. Quotas are local fairness limits, never billing.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql.expression import cast

from virelo.agents.attachment_tools import MAX_ATTACHMENTS, AttachmentError, attachment_parts
from virelo.api.deps import Principal, current_principal
from virelo.api.routers.chat import (
    ACTIVE,
    _admit,
    _get_conv,
    _model_for_turn,
    conv_out,
    lock_turns,
    msg_out,
    not_blank,
    run_out,
)
from virelo.api.routers.workspaces import MANAGERS, WRITERS, my_role, ws_out
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import (
    Asset,
    Conversation,
    Job,
    KnowledgeChunk,
    KnowledgeCollection,
    KnowledgeDocument,
    Message,
    Run,
    RunStatus,
    User,
    UserStatus,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from virelo.db.models_workspaceui import WorkspaceInvitation
from virelo.jobs.service import job_out
from virelo.services.assets import asset_out, storage_used_bytes
from virelo.services.audit import audit
from virelo.services.quotas import effective_quotas, tokens_used_24h
from virelo.temporal_client import get_client

router = APIRouter(tags=["workspace experience"])
log = logging.getLogger("virelo.workspaceui")

INVITE_DAYS = 14
MAX_PENDING_INVITES = 50
WEB_TOOLS = ("web_search", "browse", "fetch_url")


# ---------------------------------------------------------------------------- helpers


def like_pattern(q: str) -> str:
    """A case-insensitive substring pattern with LIKE wildcards escaped (backslash is the escape)."""
    q = " ".join(q.split())
    return "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"


def snippet(text: str, q: str, width: int = 140) -> str:
    """A short excerpt of `text` around the first case-insensitive occurrence of `q`."""
    flat = " ".join(text.split())
    i = flat.lower().find(" ".join(q.split()).lower())
    if i < 0:
        return flat[:width] + ("…" if len(flat) > width else "")
    start = max(0, i - width // 3)
    end = min(len(flat), start + width)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


async def _job_allowance_usage(s, user_id: uuid.UUID) -> dict[str, float]:
    """Daily job allowances used in the last 24 hours, computed exactly as job admission does."""
    from virelo.jobs.base import KINDS

    since = datetime.now(UTC) - timedelta(days=1)
    rows = (
        await s.scalars(
            select(Job).where(
                Job.created_by == user_id, Job.created_at > since, Job.status != RunStatus.failed
            )
        )
    ).all()
    used: dict[str, float] = {}
    for j in rows:
        k = KINDS.get(j.kind)
        if k is None or not k.quota:
            continue
        try:
            cost = float(k.cost(k.input_model.model_validate(j.input)))
        except Exception:  # an old job whose input no longer validates: count nothing rather than fail
            log.debug("skipping job %s in the usage summary", j.id, exc_info=True)
            continue
        used[k.quota] = used.get(k.quota, 0.0) + cost
    return used


def _web_tool_filter():
    return or_(*[Message.parts.contains(cast([{"type": "tool_call", "name": t}], JSONB)) for t in WEB_TOOLS])


# ---------------------------------------------------------------------------- home dashboard


@router.get("/workspaces/{ws_id}/home")
async def workspace_home(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    """Everything the workspace home page shows, in one round trip."""
    async with db_session(p.user.id) as s:
        role = await my_role(s, ws_id, p.user.id)
        ws = await s.get(Workspace, ws_id)
        members = await s.scalar(
            select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.workspace_id == ws_id)
        )
        convs = (
            await s.scalars(
                select(Conversation)
                .where(Conversation.workspace_id == ws_id)
                .order_by(Conversation.updated_at.desc())
                .limit(6)
            )
        ).all()
        n_convs = await s.scalar(
            select(func.count()).select_from(Conversation).where(Conversation.workspace_id == ws_id)
        )
        files = (
            await s.scalars(
                select(Asset).where(Asset.workspace_id == ws_id).order_by(Asset.created_at.desc()).limit(6)
            )
        ).all()
        n_files, files_bytes = (
            await s.execute(
                select(func.count(), func.coalesce(func.sum(Asset.size_bytes), 0)).where(
                    Asset.workspace_id == ws_id
                )
            )
        ).one()
        active_jobs = (
            await s.scalars(
                select(Job)
                .where(Job.workspace_id == ws_id, Job.status.in_(ACTIVE))
                .order_by(Job.created_at.desc())
                .limit(20)
            )
        ).all()
        recent_jobs = (
            await s.scalars(
                select(Job)
                .where(Job.workspace_id == ws_id, Job.status.not_in(ACTIVE))
                .order_by(Job.finished_at.desc().nulls_last(), Job.created_at.desc())
                .limit(5)
            )
        ).all()
        n_collections = await s.scalar(
            select(func.count())
            .select_from(KnowledgeCollection)
            .where(KnowledgeCollection.workspace_id == ws_id)
        )
        by_status = dict(
            (
                await s.execute(
                    select(KnowledgeDocument.status, func.count())
                    .where(KnowledgeDocument.workspace_id == ws_id)
                    .group_by(KnowledgeDocument.status)
                )
            ).all()
        )
        n_chunks = await s.scalar(
            select(func.count()).select_from(KnowledgeChunk).where(KnowledgeChunk.workspace_id == ws_id)
        )
        running = await s.scalar(
            select(func.count()).select_from(Run).where(Run.workspace_id == ws_id, Run.status.in_(ACTIVE))
        )
    return {
        "workspace": ws_out(ws, role, members),
        "conversations": [conv_out(c) for c in convs],
        "files": [asset_out(a) for a in files],
        "jobs": {"active": [job_out(j) for j in active_jobs], "recent": [job_out(j) for j in recent_jobs]},
        "counts": {
            "conversations": int(n_convs or 0),
            "files": int(n_files or 0),
            "files_bytes": int(files_bytes or 0),
            "members": int(members or 0),
            "answers_running": int(running or 0),
        },
        "knowledge": {
            "collections": int(n_collections or 0),
            "documents": int(sum(by_status.values())),
            "ready": int(by_status.get("ready", 0)),
            "indexing": int(by_status.get("pending", 0) + by_status.get("processing", 0)),
            "failed": int(by_status.get("failed", 0)),
            "chunks": int(n_chunks or 0),
        },
    }


# ---------------------------------------------------------------------------- the signed-in user


@router.get("/me/usage")
async def my_usage(p: Principal = Depends(current_principal)) -> dict:
    """The caller's effective local quotas and what they used (24-hour windows for daily allowances)."""
    async with db_session(p.user.id) as s:
        q = await effective_quotas(s, p.user)
        runs = await s.scalar(
            select(func.count()).select_from(Run).where(Run.created_by == p.user.id, Run.status.in_(ACTIVE))
        )
        jobs = await s.scalar(
            select(func.count()).select_from(Job).where(Job.created_by == p.user.id, Job.status.in_(ACTIVE))
        )
        owned = await s.scalar(
            select(func.count())
            .select_from(WorkspaceMember)
            .where(WorkspaceMember.user_id == p.user.id, WorkspaceMember.role == WorkspaceRole.owner)
        )
        storage = await storage_used_bytes(s, p.user.id)
        allowances = await _job_allowance_usage(s, p.user.id)
    tokens = await tokens_used_24h(p.user.id)

    def item(key: str, used: float, limit: Any, unit: str) -> dict:
        return {
            "key": key,
            "used": used,
            "limit": None if limit in (None, "") else float(limit),
            "unit": unit,
        }

    storage_limit = q.get("max_storage_gb")
    items = [
        item("max_concurrent_runs", int(runs or 0), q.get("max_concurrent_runs"), "answers"),
        item("daily_tokens", tokens, q.get("daily_tokens"), "tokens"),
        item("max_concurrent_jobs", int(jobs or 0), q.get("max_concurrent_jobs"), "jobs"),
        item(
            "max_storage_gb",
            storage,
            None if storage_limit is None else float(storage_limit) * 1024**3,
            "bytes",
        ),
        item("max_workspaces", int(owned or 0), q.get("max_workspaces"), "workspaces"),
    ]
    # Daily job allowances: every quota key that a job kind counts against (images, renders, speech, ...).
    units = {"images_per_day": "images", "documents_per_day": "documents", "renders_per_day": "renders"}
    for key in sorted(k for k in q if k.endswith("_per_day")):
        unit = units.get(key, "seconds" if "seconds" in key else "items")
        items.append(item(key, allowances.get(key, 0.0), q.get(key), unit))
    return {"items": items}


@router.get("/me/onboarding")
async def my_onboarding(p: Principal = Depends(current_principal)) -> dict:
    """First-run checklist state, derived from what the user has done (nothing extra is stored)."""
    async with db_session(p.user.id) as s:
        n_ws = await s.scalar(
            select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.user_id == p.user.id)
        )
        uploaded = await s.scalar(
            select(Asset.id).where(Asset.created_by == p.user.id, Asset.source == "upload").limit(1)
        ) or await s.scalar(
            select(KnowledgeDocument.id).where(KnowledgeDocument.created_by == p.user.id).limit(1)
        )
        asked = await s.scalar(select(Run.id).where(Run.created_by == p.user.id).limit(1))
        asked_web = await s.scalar(
            select(Message.id)
            .join(Run, Run.id == Message.run_id)
            .where(Run.created_by == p.user.id, Message.role == "assistant", _web_tool_filter())
            .limit(1)
        )
    return {
        "workspace": bool(n_ws),
        "upload": uploaded is not None,
        "ask": asked is not None,
        "web_search": asked_web is not None,
    }


# ---------------------------------------------------------------------------- search


SEARCH_TYPES = ("conversations", "files", "documents", "collections", "agents", "automations", "projects")


@router.get("/workspaces/{ws_id}/search")
async def search_workspace(
    ws_id: uuid.UUID,
    q: str = Query(min_length=1, max_length=200),
    types: str = "",
    limit: int = Query(default=6, ge=1, le=25),
    p: Principal = Depends(current_principal),
) -> dict:
    """Search names and titles across the workspace (and conversation messages). Substring match, case-insensitive;
    knowledge passages have their own semantic search (POST /workspaces/{ws}/knowledge/search)."""
    from virelo.db.models_agents import Agent
    from virelo.db.models_automation import Automation
    from virelo.db.models_coding import CodeProject

    query = " ".join(q.split())
    if not query:
        raise HTTPException(422, "Type something to search for.")
    wanted = {t for t in types.split(",") if t} or set(SEARCH_TYPES)
    unknown = wanted - set(SEARCH_TYPES)
    if unknown:
        raise HTTPException(422, f"Unknown search type: {', '.join(sorted(unknown))}.")
    pat = like_pattern(query)
    out: dict[str, list[dict]] = {}
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        if "conversations" in wanted:
            convs = (
                await s.scalars(
                    select(Conversation)
                    .where(Conversation.workspace_id == ws_id, Conversation.title.ilike(pat, escape="\\"))
                    .order_by(Conversation.updated_at.desc())
                    .limit(limit)
                )
            ).all()
            found = [{**conv_out(c), "snippet": None} for c in convs]
            seen = {c.id for c in convs}
            if len(found) < limit:
                hits = (
                    await s.execute(
                        select(Message.conversation_id, Message.content, Conversation)
                        .join(Conversation, Conversation.id == Message.conversation_id)
                        .where(Message.workspace_id == ws_id, Message.content.ilike(pat, escape="\\"))
                        .order_by(Message.seq.desc())
                        .limit(200)
                    )
                ).all()
                for conv_id, content, c in hits:
                    if conv_id in seen:
                        continue
                    seen.add(conv_id)
                    found.append({**conv_out(c), "snippet": snippet(content, query)})
                    if len(found) >= limit:
                        break
            out["conversations"] = found
        if "files" in wanted:
            rows = (
                await s.scalars(
                    select(Asset)
                    .where(Asset.workspace_id == ws_id, Asset.name.ilike(pat, escape="\\"))
                    .order_by(Asset.created_at.desc())
                    .limit(limit)
                )
            ).all()
            out["files"] = [asset_out(a) for a in rows]
        if "documents" in wanted:
            rows = (
                await s.scalars(
                    select(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.workspace_id == ws_id,
                        or_(
                            KnowledgeDocument.title.ilike(pat, escape="\\"),
                            KnowledgeDocument.source_url.ilike(pat, escape="\\"),
                        ),
                    )
                    .order_by(KnowledgeDocument.created_at.desc())
                    .limit(limit)
                )
            ).all()
            out["documents"] = [
                {
                    "id": str(d.id),
                    "collection_id": str(d.collection_id),
                    "title": d.title,
                    "source_url": d.source_url,
                    "status": d.status,
                }
                for d in rows
            ]
        if "collections" in wanted:
            rows = (
                await s.scalars(
                    select(KnowledgeCollection)
                    .where(
                        KnowledgeCollection.workspace_id == ws_id,
                        KnowledgeCollection.name.ilike(pat, escape="\\"),
                    )
                    .order_by(KnowledgeCollection.name)
                    .limit(limit)
                )
            ).all()
            out["collections"] = [
                {"id": str(c.id), "name": c.name, "description": c.description} for c in rows
            ]
        if "agents" in wanted:
            rows = (
                await s.scalars(
                    select(Agent)
                    .where(
                        Agent.workspace_id == ws_id,
                        or_(Agent.name.ilike(pat, escape="\\"), Agent.slug.ilike(pat, escape="\\")),
                    )
                    .order_by(Agent.name)
                    .limit(limit)
                )
            ).all()
            out["agents"] = [
                {"id": str(a.id), "name": a.name, "slug": a.slug, "enabled": a.enabled} for a in rows
            ]
        if "automations" in wanted:
            rows = (
                await s.scalars(
                    select(Automation)
                    .where(Automation.workspace_id == ws_id, Automation.name.ilike(pat, escape="\\"))
                    .order_by(Automation.name)
                    .limit(limit)
                )
            ).all()
            out["automations"] = [{"id": str(a.id), "name": a.name, "enabled": a.enabled} for a in rows]
        if "projects" in wanted:
            rows = (
                await s.scalars(
                    select(CodeProject)
                    .where(CodeProject.workspace_id == ws_id, CodeProject.name.ilike(pat, escape="\\"))
                    .order_by(CodeProject.name)
                    .limit(limit)
                )
            ).all()
            out["projects"] = [{"id": str(c.id), "name": c.name} for c in rows]
    return {"query": query, "results": out}


# ---------------------------------------------------------------------------- retry / edit the last message


class RetryIn(BaseModel):
    # None: answer the last message again. A string: replace the last message's text first (edit and resend).
    content: str | None = Field(default=None, min_length=1, max_length=100_000)
    # None: keep the message's attachments. A list (may be empty): replace them.
    attachments: list[uuid.UUID] | None = Field(default=None, max_length=MAX_ATTACHMENTS)

    _not_blank = field_validator("content")(not_blank)


@router.post("/conversations/{conv_id}/retry", status_code=201)
async def retry_last(conv_id: uuid.UUID, body: RetryIn, p: Principal = Depends(current_principal)) -> dict:
    """Answer the conversation's last user message again, optionally after editing it.

    The previous answer is removed from the conversation and its run is detached from it (the run stays for
    usage accounting), so the new answer does not see it in its history."""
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
            raise HTTPException(409, "Wait for the current answer to finish (or stop it) first.")
        last = await s.scalar(
            select(Message)
            .where(Message.conversation_id == conv_id, Message.role == "user")
            .order_by(Message.seq.desc())
            .limit(1)
        )
        if last is None:
            raise HTTPException(409, "There is no message to answer again.")
        editing = body.content is not None or body.attachments is not None
        if editing and last.created_by != p.user.id:
            raise HTTPException(403, "You can only edit your own message.")
        parts = None
        if body.attachments is not None:
            try:
                parts = await attachment_parts(s, c.workspace_id, body.attachments)
            except AttachmentError as e:
                raise HTTPException(422, str(e)) from e
        await _admit(s, p)
        # The same model as a new message would use (the conversation's, its agent's or the workspace's), with
        # the same refusals; regenerating used to fall back to the local model silently.
        choice = await _model_for_turn(s, c, p)
        old_run = last.run_id
        await s.execute(delete(Message).where(Message.conversation_id == conv_id, Message.seq > last.seq))
        if old_run is not None:
            await s.execute(
                update(Run)
                .where(Run.id == old_run, Run.conversation_id == conv_id)
                .values(conversation_id=None)
            )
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
        last.run_id = run.id
        if body.content is not None:
            last.content = body.content
        if parts is not None:
            last.parts = parts
        c.updated_at = func.now()
        await s.flush()
        await s.refresh(last)
        await s.refresh(run)
    try:
        client = await get_client()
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
    return {"message": msg_out(last), "run": run_out(run)}


# ---------------------------------------------------------------------------- invitations


def invitation_out(i: WorkspaceInvitation, inviter: User | None = None) -> dict:
    expired = i.status == "pending" and i.expires_at <= datetime.now(UTC)
    return {
        "id": str(i.id),
        "workspace_id": str(i.workspace_id),
        "workspace_name": i.workspace_name,
        "email": i.email,
        "role": i.role.value,
        "status": "expired" if expired else i.status,
        "invited_by": (
            {"id": str(inviter.id), "name": inviter.name, "email": inviter.email}
            if inviter is not None
            else None
        ),
        "created_at": i.created_at.isoformat() if i.created_at else None,
        "expires_at": i.expires_at.isoformat() if i.expires_at else None,
        "responded_at": i.responded_at.isoformat() if i.responded_at else None,
    }


class InviteIn(BaseModel):
    email: EmailStr
    role: WorkspaceRole = WorkspaceRole.member


@router.get("/workspaces/{ws_id}/invitations")
async def list_invitations(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) not in MANAGERS:
            raise HTTPException(403, "Only workspace owners and admins can see invitations.")
        rows = (
            await s.execute(
                select(WorkspaceInvitation, User)
                .outerjoin(User, User.id == WorkspaceInvitation.invited_by)
                .where(WorkspaceInvitation.workspace_id == ws_id)
                .order_by(WorkspaceInvitation.created_at.desc())
                .limit(100)
            )
        ).all()
    return [invitation_out(i, u) for i, u in rows]


def _invite_email(inviter: User, ws_name: str, role: str) -> tuple[str, str]:
    base = get_settings().public_url.rstrip("/")
    who = inviter.name or inviter.email
    how = (
        f"Create an account at {base}/signup with this email address. Once an administrator has approved it, "
        f"sign in and accept the invitation on your home page ({base}/home)."
    )
    text = (
        f'{who} invited you to the workspace "{ws_name}" on Virelo as {role}.\n\n{how}\n\n'
        f"The invitation expires in {INVITE_DAYS} days. If you did not expect it, you can ignore this email."
    )
    return f"{who} invited you to {ws_name} on Virelo", text


@router.post("/workspaces/{ws_id}/invitations", status_code=201)
async def create_invitation(
    ws_id: uuid.UUID, body: InviteIn, p: Principal = Depends(current_principal)
) -> dict:
    from virelo.collab import notifications
    from virelo.services import email as email_service

    email = str(body.email).strip()
    async with db_session(p.user.id) as s:
        role = await my_role(s, ws_id, p.user.id)
        if role not in MANAGERS:
            raise HTTPException(403, "Only workspace owners and admins can invite people.")
        if body.role == WorkspaceRole.owner and role != WorkspaceRole.owner:
            raise HTTPException(403, "Only an owner can invite another owner.")
        user = await s.scalar(select(User).where(func.lower(User.email) == email.lower()))
        if user is not None and await s.get(WorkspaceMember, (ws_id, user.id)):
            raise HTTPException(409, "Already a member.")
        pending = (
            await s.scalars(
                select(WorkspaceInvitation).where(
                    WorkspaceInvitation.workspace_id == ws_id, WorkspaceInvitation.status == "pending"
                )
            )
        ).all()
        now = datetime.now(UTC)
        for old in pending:
            if old.email.lower() == email.lower():
                if old.expires_at > now:
                    raise HTTPException(409, "That address already has an open invitation.")
                old.status = "revoked"  # an expired one is replaced
        await s.flush()
        if sum(1 for o in pending if o.status == "pending" and o.expires_at > now) >= MAX_PENDING_INVITES:
            raise HTTPException(429, f"This workspace already has {MAX_PENDING_INVITES} open invitations.")
        ws = await s.get(Workspace, ws_id)
        inv = WorkspaceInvitation(
            workspace_id=ws_id,
            workspace_name=ws.name,
            email=email,
            role=body.role,
            status="pending",
            invited_by=p.user.id,
            expires_at=now + timedelta(days=INVITE_DAYS),
        )
        s.add(inv)
        await s.flush()
        await s.refresh(inv)
        await audit(
            s,
            "workspace.invite",
            actor=p.user.id,
            target_type="invitation",
            target_id=inv.id,
            workspace_id=ws_id,
            role=body.role.value,
        )
        # Only an account that confirmed this address hears about it (and can accept it).
        active = user is not None and user.status == UserStatus.active and user.email_verified_at is not None
        outbox = None
        if user is None:
            # No account yet: email the address so they can sign up (nothing is sent when no email provider is
            # configured). People with an account get an in-app notification, which emails per their settings.
            subject, text = _invite_email(p.user, ws.name, body.role.value)
            outbox = await email_service.enqueue(s, email, subject, text)
        out = invitation_out(inv, p.user)
    if outbox is not None:
        from virelo.temporal_client import start_email

        try:
            await start_email(str(outbox))
        except Exception:  # the outbox row remains; administrators can resend it
            log.warning("could not queue the invitation email %s", outbox, exc_info=True)
    if active:
        await notifications.notify(
            user.id,
            "workspace_invite",
            f"{p.user.name or p.user.email} invited you to {ws.name}",
            body=f"Role: {body.role.value}. Accept or decline it on your home page.",
            link="/home",
            actor_id=p.user.id,
            data={"role": body.role.value, "invitation_id": out["id"]},
        )
    return out


async def _visible_invitation(s, inv_id: uuid.UUID) -> WorkspaceInvitation:
    inv = await s.get(WorkspaceInvitation, inv_id)
    if inv is None:
        raise HTTPException(404, "Invitation not found")
    return inv


@router.delete("/invitations/{inv_id}", status_code=204)
async def revoke_invitation(inv_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        inv = await _visible_invitation(s, inv_id)
        role = await s.scalar(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == inv.workspace_id, WorkspaceMember.user_id == p.user.id
            )
        )
        if role not in MANAGERS:
            raise HTTPException(404, "Invitation not found")
        if inv.status == "pending":
            inv.status = "revoked"
            inv.responded_at = func.now()
            await audit(
                s,
                "workspace.invite_revoke",
                actor=p.user.id,
                target_type="invitation",
                target_id=inv.id,
                workspace_id=inv.workspace_id,
            )


@router.get("/me/invitations")
async def my_invitations(p: Principal = Depends(current_principal)) -> list[dict]:
    """Open invitations addressed to the caller's email (once they have confirmed it)."""
    if p.user.email_verified_at is None:
        return []
    async with db_session(p.user.id) as s:
        rows = (
            await s.execute(
                select(WorkspaceInvitation, User)
                .outerjoin(User, User.id == WorkspaceInvitation.invited_by)
                .where(
                    func.lower(WorkspaceInvitation.email) == p.user.email.lower(),
                    WorkspaceInvitation.status == "pending",
                    WorkspaceInvitation.expires_at > func.now(),
                )
                .order_by(WorkspaceInvitation.created_at.desc())
            )
        ).all()
    return [invitation_out(i, u) for i, u in rows]


async def _own_open_invitation(s, inv_id: uuid.UUID, p: Principal) -> WorkspaceInvitation:
    inv = await _visible_invitation(s, inv_id)
    if inv.email.lower() != p.user.email.lower():
        raise HTTPException(404, "Invitation not found")
    if inv.status != "pending" or inv.expires_at <= datetime.now(UTC):
        raise HTTPException(409, "This invitation is no longer open.")
    return inv


@router.post("/invitations/{inv_id}/accept")
async def accept_invitation(inv_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    if p.user.status != UserStatus.active:
        raise HTTPException(403, "Your account is not active.")
    if p.user.email_verified_at is None:
        # The invitation is for whoever owns the address; an account whose address was never confirmed
        # (for example one approved directly by an administrator) hasn't shown that it does.
        raise HTTPException(
            403,
            detail={
                "code": "email_unverified",
                "message": "Confirm your email address first: use “Forgot password” on the sign-in page "
                "to get a link sent to it.",
            },
        )
    async with db_session(p.user.id) as s:
        # One answer at a time: a double-click must not insert the membership twice (a 500).
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"invitation:{inv_id}"}
        )
        inv = await _own_open_invitation(s, inv_id, p)
        existing = await s.get(WorkspaceMember, (inv.workspace_id, p.user.id))
        if existing is None:
            # Allowed by the wm_insert_invited policy only while this invitation is pending and unexpired.
            s.add(WorkspaceMember(workspace_id=inv.workspace_id, user_id=p.user.id, role=inv.role))
            await s.flush()
        inv.status = "accepted"
        inv.responded_at = func.now()
        await audit(
            s,
            "workspace.invite_accept",
            actor=p.user.id,
            target_type="invitation",
            target_id=inv.id,
            workspace_id=inv.workspace_id,
            role=inv.role.value,
        )
        ws = await s.get(Workspace, inv.workspace_id)
        role = existing.role if existing is not None else inv.role
        n = await s.scalar(
            select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.workspace_id == ws.id)
        )
        return ws_out(ws, role, n)


@router.post("/invitations/{inv_id}/decline", status_code=204)
async def decline_invitation(inv_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"invitation:{inv_id}"}
        )
        inv = await _own_open_invitation(s, inv_id, p)
        inv.status = "declined"
        inv.responded_at = func.now()
        await audit(
            s,
            "workspace.invite_decline",
            actor=p.user.id,
            target_type="invitation",
            target_id=inv.id,
            workspace_id=inv.workspace_id,
        )
