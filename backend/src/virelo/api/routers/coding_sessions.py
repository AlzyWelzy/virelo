# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding sessions and project environment variables (docs/CODING_SESSIONS.md).

A session is a conversation with the coding agent that works on its own branch, in its own git worktree of a
project, on the server. Its turns are durable chat runs: they go on when the browser, editor or laptop that
started them disconnects, and anyone in the workspace can follow them from another device (viewers read only).
The worktree's files, git, commands, code index and terminal are the project's endpoints with `?session=<id>`.

Access follows the project: members read, owners/admins/members change. Every change is audited.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, exists, func, or_, select

from virelo.api.deps import Principal, client_ip, current_principal, rate_limit
from virelo.api.routers import chat
from virelo.api.routers.coding import _need_ready, _need_writer, _sb, project_out
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.db import db_session
from virelo.db.models import Conversation, Message, Run, RunStatus, WorkspaceRole
from virelo.db.models_coding import CodeChunk, CodeConversationLink, CodeProject, CodeProjectEnv, CodeSession
from virelo.jobs.handlers.coding import git_identity
from virelo.services import coding as ops
from virelo.services import coding_env
from virelo.services import coding_sessions as git
from virelo.services.audit import audit
from virelo.services.sandbox import SandboxClient, SandboxError, Target, target_for

router = APIRouter(tags=["coding"])

MAX_ACTIVE_SESSIONS = 20  # per project: each has a worktree in the project's sandbox and disk quota
CONTINUE = "Continue where you left off."


# ---------------------------------------------------------------------------- helpers


def session_out(cs: CodeSession, *, run: Run | None = None, head: dict[str, Any] | None = None) -> dict:
    out: dict[str, Any] = {
        "id": str(cs.id),
        "workspace_id": str(cs.workspace_id),
        "project_id": str(cs.project_id),
        "conversation_id": str(cs.conversation_id),
        "title": cs.title,
        "branch": cs.branch,
        "base_branch": cs.base_branch,
        "base_commit": cs.base_commit,
        "status": cs.status,
        "forked_from": str(cs.forked_from) if cs.forked_from else None,
        "created_by": str(cs.created_by) if cs.created_by else None,
        "created_at": cs.created_at.isoformat() if cs.created_at else None,
        "updated_at": cs.updated_at.isoformat() if cs.updated_at else None,
        "archived_at": cs.archived_at.isoformat() if cs.archived_at else None,
        "latest_run": chat.run_out(run) if run else None,
    }
    if head is not None:
        out["worktree"] = head
    return out


def _slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-")
    return s or "session"


async def _latest_run(s, conversation_id: uuid.UUID) -> Run | None:
    return await s.scalar(
        select(Run).where(Run.conversation_id == conversation_id).order_by(Run.created_at.desc()).limit(1)
    )


async def _load(s, session_id: uuid.UUID, p: Principal) -> tuple[CodeSession, CodeProject, WorkspaceRole]:
    cs = await s.get(CodeSession, session_id)
    if cs is None:
        raise HTTPException(404, "Session not found")
    proj = await s.get(CodeProject, cs.project_id)
    if proj is None:
        raise HTTPException(404, "Session not found")
    return cs, proj, await my_role(s, cs.workspace_id, p.user.id)


async def _change_ctx(
    session_id: uuid.UUID,
    p: Principal,
    request: Request | None,
    action: str,
    *,
    idle: bool = False,
    **details: Any,
) -> tuple[CodeSession, CodeProject]:
    """Load a session for a change: writer, project ready, (optionally) no turn running; audited."""
    async with db_session(p.user.id) as s:
        cs, proj, role = await _load(s, session_id, p)
        _need_writer(role)
        _need_ready(proj)
        if idle:
            run = await _latest_run(s, cs.conversation_id)
            if run is not None and run.status in chat.ACTIVE:
                raise HTTPException(409, "The agent is working in this session: stop it first.")
        await audit(
            s,
            action,
            actor=p.user.id,
            target_type="code_session",
            target_id=cs.id,
            workspace_id=cs.workspace_id,
            ip=client_ip(request) if request else "",
            project=str(proj.id),
            **details,
        )
    return cs, proj


def _need_active(cs: CodeSession) -> None:
    if cs.status != "active":
        raise HTTPException(409, "The session is archived. Restore it first.")


def _targets(proj: CodeProject, cs: CodeSession) -> tuple[Target, Target]:
    main = target_for(proj)
    return main, git.session_target(main, cs.id)


async def session_for_conversation(s, conversation_id: uuid.UUID) -> CodeSession | None:
    return await s.scalar(select(CodeSession).where(CodeSession.conversation_id == conversation_id))


# ---------------------------------------------------------------------------- create, list, show


class SessionIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    base_branch: str | None = Field(default=None, max_length=200)
    branch: str | None = Field(default=None, max_length=200)
    # The first instruction for the agent; the session starts working at once when given.
    prompt: str | None = Field(default=None, max_length=100_000)

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Give the session a title.")
        return v.strip()


async def open_session(
    p: Principal,
    proj: CodeProject,
    *,
    title: str,
    base_branch: str | None = None,
    branch: str | None = None,
    ip: str = "",
    **audit_details: Any,
) -> CodeSession:
    """Create a session: its branch and worktree in the sandbox, its conversation, the row and the audit entry.
    The caller has checked that `p` may change the project. Also used by coding teams."""
    async with db_session(p.user.id) as s:
        active = await s.scalar(
            select(func.count())
            .select_from(CodeSession)
            .where(CodeSession.project_id == proj.id, CodeSession.status == "active")
        )
    if active >= MAX_ACTIVE_SESSIONS:
        raise HTTPException(409, f"This project has {active} active sessions. Archive one first.")
    sid = uuid.uuid4()
    main = target_for(proj)
    base = base_branch or (await _sb(ops.git_branches(SandboxClient(), main)))["current"]
    if not base:
        raise HTTPException(409, "The project's checkout is not on a branch: choose the base branch.")
    branch = branch or f"virelo/{_slug(title)}-{sid.hex[:6]}"
    try:
        ops.check_branch(branch)
        ops.check_branch(base)
    except SandboxError as e:
        raise HTTPException(400, e.message) from e
    base_commit = await _sb(git.create_worktree(SandboxClient(), main, sid, branch, base))
    try:
        async with db_session(p.user.id) as s:
            conv = Conversation(workspace_id=proj.workspace_id, title=title, created_by=p.user.id)
            s.add(conv)
            await s.flush()
            s.add(
                CodeConversationLink(
                    conversation_id=conv.id,
                    workspace_id=proj.workspace_id,
                    project_id=proj.id,
                    created_by=p.user.id,
                )
            )
            cs = CodeSession(
                id=sid,
                workspace_id=proj.workspace_id,
                project_id=proj.id,
                conversation_id=conv.id,
                title=title,
                branch=branch,
                base_branch=base,
                base_commit=base_commit,
                created_by=p.user.id,
            )
            s.add(cs)
            await audit(
                s,
                "coding.session.create",
                actor=p.user.id,
                target_type="code_session",
                target_id=sid,
                workspace_id=proj.workspace_id,
                ip=ip,
                project=str(proj.id),
                branch=branch,
                base=base,
                **audit_details,
            )
            await s.flush()
            await s.refresh(cs)
    except Exception:
        await git.delete_git(SandboxClient(), main, sid, branch)
        raise
    return cs


@router.post("/code/projects/{project_id}/sessions", status_code=201)
async def create_session(
    project_id: uuid.UUID, body: SessionIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    await rate_limit(f"code-session:{p.user.id}", 30, 3600)
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        if proj is None:
            raise HTTPException(404, "Project not found")
        _need_writer(await my_role(s, proj.workspace_id, p.user.id))
        _need_ready(proj)
    cs = await open_session(
        p, proj, title=body.title, base_branch=body.base_branch, branch=body.branch, ip=client_ip(request)
    )
    out: dict[str, Any] = {"session": session_out(cs)}
    if body.prompt and body.prompt.strip():
        sent = await chat.send_message(cs.conversation_id, chat.MessageIn(content=body.prompt), p)
        out["run"] = sent["run"]
        out["session"]["latest_run"] = sent["run"]
    return out


@router.get("/code/projects/{project_id}/sessions")
async def list_sessions(
    project_id: uuid.UUID,
    status: Literal["active", "archived", "all"] = "active",
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    """The project's sessions, most recently active first. `q` searches titles and the conversations."""
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        if proj is None:
            raise HTTPException(404, "Project not found")
        stmt = select(CodeSession).where(CodeSession.project_id == project_id)
        if status != "all":
            stmt = stmt.where(CodeSession.status == status)
        if q and q.strip():
            like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            stmt = stmt.where(
                or_(
                    CodeSession.title.ilike(like, escape="\\"),
                    CodeSession.branch.ilike(like, escape="\\"),
                    exists().where(
                        Message.conversation_id == CodeSession.conversation_id,
                        Message.content.ilike(like, escape="\\"),
                    ),
                )
            )
        rows = (await s.scalars(stmt.order_by(CodeSession.updated_at.desc()).limit(limit))).all()
        out = []
        for cs in rows:
            out.append(session_out(cs, run=await _latest_run(s, cs.conversation_id)))
    return out


@router.get("/code/sessions/{session_id}")
async def get_session(session_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        cs, proj, _ = await _load(s, session_id, p)
        run = await _latest_run(s, cs.conversation_id)
    head = None
    if cs.status == "active" and proj.status == "ready":
        try:
            head = await git.head(SandboxClient(), git.session_target(target_for(proj), cs.id))
        except SandboxError as e:
            head = {"error": e.message}
    return {**session_out(cs, run=run, head=head), "project": project_out(proj)}


class SessionPatch(BaseModel):
    title: str = Field(min_length=1, max_length=300)


@router.patch("/code/sessions/{session_id}")
async def rename_session(
    session_id: uuid.UUID, body: SessionPatch, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    await _change_ctx(session_id, p, request, "coding.session.rename")
    async with db_session(p.user.id) as s:
        cs = await s.get(CodeSession, session_id)
        cs.title = body.title.strip()
        conv = await s.get(Conversation, cs.conversation_id)
        if conv is not None:
            conv.title = cs.title
        cs.updated_at = func.now()
        await s.flush()
        await s.refresh(cs)
    return session_out(cs)


# ---------------------------------------------------------------------------- the agent


async def _touch(p: Principal, session_id: uuid.UUID) -> None:
    async with db_session(p.user.id) as s:
        cs = await s.get(CodeSession, session_id)
        if cs is not None:
            cs.updated_at = func.now()


@router.post("/code/sessions/{session_id}/messages", status_code=201)
async def send(
    session_id: uuid.UUID, body: chat.MessageIn, p: Principal = Depends(current_principal)
) -> dict:
    """Give the agent an instruction. Follow the answer with GET /runs/{run}/events (Server-Sent Events, which
    resume after a disconnect) or by polling GET /code/sessions/{id}."""
    async with db_session(p.user.id) as s:
        cs, proj, role = await _load(s, session_id, p)
    _need_writer(role)
    _need_ready(proj)
    _need_active(cs)
    out = await chat.send_message(cs.conversation_id, body, p)
    await _touch(p, session_id)
    return out


async def _stop(p: Principal, cs: CodeSession) -> bool:
    async with db_session(p.user.id) as s:
        run = await _latest_run(s, cs.conversation_id)
    if run is None or run.status not in chat.ACTIVE:
        return False
    await chat.cancel_run(run.id, p)
    return True


@router.post("/code/sessions/{session_id}/cancel")
async def cancel(session_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    """Stop the agent's current turn. The files stay as they are."""
    cs, _ = await _change_ctx(session_id, p, request, "coding.session.cancel")
    return {"stopped": await _stop(p, cs)}


@router.post("/code/sessions/{session_id}/pause")
async def pause(session_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    """Stop the current turn and save a checkpoint; `resume` continues later, from any device."""
    cs, proj = await _change_ctx(session_id, p, request, "coding.session.pause")
    _need_active(cs)
    stopped = await _stop(p, cs)
    _, t = _targets(proj, cs)
    cp = await _sb(git.checkpoint(SandboxClient(), t, cs.id, "Paused", git_identity(p.user)))
    return {"stopped": stopped, "checkpoint": cp}


class ResumeIn(BaseModel):
    content: str | None = Field(default=None, max_length=100_000)


@router.post("/code/sessions/{session_id}/resume", status_code=201)
async def resume(session_id: uuid.UUID, body: ResumeIn, p: Principal = Depends(current_principal)) -> dict:
    """Start the next turn: the given instruction, or "Continue where you left off."."""
    text = (body.content or "").strip() or CONTINUE
    return await send(session_id, chat.MessageIn(content=text), p)


# ---------------------------------------------------------------------------- changes and checkpoints


@router.get("/code/sessions/{session_id}/changes")
async def changes(
    session_id: uuid.UUID, patch: bool = False, p: Principal = Depends(current_principal)
) -> dict:
    """Files changed since the session started (commits and uncommitted work), and conflicts with the base
    branch as it is now (null when the base branch is gone)."""
    async with db_session(p.user.id) as s:
        cs, proj, _ = await _load(s, session_id, p)
    _need_ready(proj)
    _need_active(cs)
    _, t = _targets(proj, cs)
    res = await _sb(
        git.changes(SandboxClient(), t, cs.base_commit, cs.base_branch, git_identity(p.user), patch=patch)
    )
    return {"branch": cs.branch, "base_branch": cs.base_branch, "base_commit": cs.base_commit, **res}


@router.get("/code/sessions/{session_id}/checkpoints")
async def checkpoints(session_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        cs, proj, _ = await _load(s, session_id, p)
    _need_ready(proj)
    return await _sb(git.list_checkpoints(SandboxClient(), target_for(proj), cs.id))


class CheckpointIn(BaseModel):
    message: str = Field(default="Checkpoint", max_length=500)


@router.post("/code/sessions/{session_id}/checkpoints", status_code=201)
async def save_checkpoint(
    session_id: uuid.UUID, body: CheckpointIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    cs, proj = await _change_ctx(session_id, p, request, "coding.session.checkpoint")
    _need_active(cs)
    _, t = _targets(proj, cs)
    return await _sb(git.checkpoint(SandboxClient(), t, cs.id, body.message, git_identity(p.user)))


@router.post("/code/sessions/{session_id}/checkpoints/{checkpoint_id}/restore")
async def restore_checkpoint(
    session_id: uuid.UUID, checkpoint_id: str, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Put the files and branch back as they were at a checkpoint. The current state is saved as a checkpoint
    first, so this can be undone."""
    cs, proj = await _change_ctx(
        session_id, p, request, "coding.session.restore_checkpoint", idle=True, checkpoint=checkpoint_id[:40]
    )
    _need_active(cs)
    _, t = _targets(proj, cs)
    return await _sb(git.restore(SandboxClient(), t, cs.id, checkpoint_id, git_identity(p.user)))


# ---------------------------------------------------------------------------- fork, archive, delete


class ForkIn(BaseModel):
    title: str | None = Field(default=None, max_length=300)


@router.post("/code/sessions/{session_id}/fork", status_code=201)
async def fork(
    session_id: uuid.UUID, body: ForkIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """A new session that starts from this one: its files as they are now, on a new branch, and a copy of the
    conversation so the agent knows what was done."""
    cs, proj = await _change_ctx(session_id, p, request, "coding.session.fork", idle=True)
    _need_active(cs)
    async with db_session(p.user.id) as s:
        active = await s.scalar(
            select(func.count())
            .select_from(CodeSession)
            .where(CodeSession.project_id == proj.id, CodeSession.status == "active")
        )
    if active >= MAX_ACTIVE_SESSIONS:
        raise HTTPException(409, f"This project has {active} active sessions. Archive one first.")
    title = (body.title or "").strip() or f"{cs.title} (fork)"
    nid = uuid.uuid4()
    branch = f"virelo/{_slug(title)}-{nid.hex[:6]}"
    main = target_for(proj)
    await _sb(git.fork_worktree(SandboxClient(), main, cs.id, nid, branch, git_identity(p.user)))
    try:
        async with db_session(p.user.id) as s:
            conv = Conversation(workspace_id=cs.workspace_id, title=title, created_by=p.user.id)
            s.add(conv)
            await s.flush()
            s.add(
                CodeConversationLink(
                    conversation_id=conv.id,
                    workspace_id=cs.workspace_id,
                    project_id=proj.id,
                    created_by=p.user.id,
                )
            )
            await _copy_history(s, cs.conversation_id, conv)
            new = CodeSession(
                id=nid,
                workspace_id=cs.workspace_id,
                project_id=proj.id,
                conversation_id=conv.id,
                title=title,
                branch=branch,
                base_branch=cs.base_branch,
                base_commit=cs.base_commit,
                forked_from=cs.id,
                created_by=p.user.id,
            )
            s.add(new)
            await s.flush()
            await s.refresh(new)
    except Exception:
        await git.delete_git(SandboxClient(), main, nid, branch)
        raise
    return session_out(new)


async def _copy_history(s, source: uuid.UUID, conv: Conversation) -> None:
    """Copy the finished turns of a conversation: the messages, and the model history of successful runs (so the
    next turn continues from them). Usage is not copied: it was counted once."""
    runs = (
        await s.scalars(
            select(Run)
            .where(Run.conversation_id == source, Run.status == RunStatus.succeeded)
            .order_by(Run.created_at)
        )
    ).all()
    new_run: dict[uuid.UUID, uuid.UUID] = {}
    for r in runs:
        nr = Run(
            workspace_id=conv.workspace_id,
            conversation_id=conv.id,
            kind=r.kind,
            status=RunStatus.succeeded,
            workflow_id=f"fork-{r.id}",
            model=r.model,
            model_messages=r.model_messages,
            usage={},
            created_by=r.created_by,
            started_at=r.started_at,
            finished_at=r.finished_at,
        )
        s.add(nr)
        await s.flush()
        new_run[r.id] = nr.id
    msgs = (
        await s.scalars(select(Message).where(Message.conversation_id == source).order_by(Message.seq))
    ).all()
    for m in msgs:
        if m.run_id is not None and m.run_id not in new_run:
            continue  # a turn that failed or was stopped
        s.add(
            Message(
                workspace_id=conv.workspace_id,
                conversation_id=conv.id,
                role=m.role,
                content=m.content,
                parts=m.parts,
                run_id=new_run.get(m.run_id) if m.run_id else None,
                created_by=m.created_by,
            )
        )


@router.post("/code/sessions/{session_id}/archive")
async def archive(session_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    """Save a checkpoint and remove the worktree (the branch and checkpoints stay); `unarchive` brings it back."""
    cs, proj = await _change_ctx(session_id, p, request, "coding.session.archive", idle=True)
    _need_active(cs)
    main, t = _targets(proj, cs)
    sb = SandboxClient()
    head = await _sb(git.head(sb, t))
    if head.get("present"):
        await _sb(git.checkpoint(sb, t, cs.id, "Archived", git_identity(p.user)))
    await _sb(git.remove_worktree(sb, main, cs.id))
    async with db_session(p.user.id) as s:
        row = await s.get(CodeSession, session_id)
        row.status, row.archived_at, row.updated_at = "archived", func.now(), func.now()
        await s.flush()
        await s.refresh(row)
    return session_out(row)


@router.post("/code/sessions/{session_id}/unarchive")
async def unarchive(
    session_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    cs, proj = await _change_ctx(session_id, p, request, "coding.session.unarchive")
    if cs.status == "active":
        return session_out(cs)
    async with db_session(p.user.id) as s:
        active = await s.scalar(
            select(func.count())
            .select_from(CodeSession)
            .where(CodeSession.project_id == proj.id, CodeSession.status == "active")
        )
    if active >= MAX_ACTIVE_SESSIONS:
        raise HTTPException(409, f"This project has {active} active sessions. Archive one first.")
    await _sb(git.readd_worktree(SandboxClient(), target_for(proj), cs.id, cs.branch))
    async with db_session(p.user.id) as s:
        row = await s.get(CodeSession, session_id)
        row.status, row.archived_at, row.updated_at = "active", None, func.now()
        await s.flush()
        await s.refresh(row)
    return session_out(row)


@router.delete("/code/sessions/{session_id}", status_code=204)
async def delete_session(
    session_id: uuid.UUID,
    request: Request,
    keep_branch: bool = False,
    p: Principal = Depends(current_principal),
) -> None:
    """Delete the session: its worktree, checkpoints, conversation and search vectors, and its branch unless
    `keep_branch` (keep it when the work was merged or pushed)."""
    cs, proj = await _change_ctx(
        session_id, p, request, "coding.session.delete", idle=True, keep_branch=keep_branch
    )
    main = target_for(proj)
    sb = SandboxClient()
    if keep_branch:
        await _sb(git.remove_worktree(sb, main, cs.id))
        await _sb(git._sh(sb, git.main_target(main), _DROP_REFS, f"{git.CKPT_PREFIX}/{cs.id}"))
    else:
        await _sb(git.delete_git(sb, main, cs.id, cs.branch))
    async with db_session(p.user.id) as s:
        await s.execute(
            delete(CodeChunk).where(CodeChunk.project_id == proj.id, CodeChunk.scope == str(cs.id))
        )
        conv = await s.get(Conversation, cs.conversation_id)
        if conv is not None:
            await s.delete(conv)  # the session row goes with it (ON DELETE CASCADE)


_DROP_REFS = (
    r"""git for-each-ref --format='%(refname)' "$1/" | while read -r r; do git update-ref -d "$r"; done"""
)


# ---------------------------------------------------------------------------- environment variables


def env_out(e: CodeProjectEnv) -> dict:
    return {
        "name": e.name,
        "secret": e.secret,
        "updated_at": e.updated_at.isoformat() if e.updated_at else None,
        "updated_by": str(e.updated_by) if e.updated_by else None,
    }


@router.get("/code/projects/{project_id}/env")
async def list_env(project_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    """The project's variable names (values are never returned)."""
    async with db_session(p.user.id) as s:
        if await s.get(CodeProject, project_id) is None:
            raise HTTPException(404, "Project not found")
        rows = (
            await s.scalars(
                select(CodeProjectEnv)
                .where(CodeProjectEnv.project_id == project_id)
                .order_by(CodeProjectEnv.name)
            )
        ).all()
    return [env_out(e) for e in rows]


class EnvIn(BaseModel):
    value: str = Field(max_length=coding_env.MAX_VALUE)
    secret: bool = True

    @field_validator("value")
    @classmethod
    def _value(cls, v: str) -> str:
        if "\x00" in v:
            raise ValueError("The value cannot contain a NUL character.")
        return v


@router.put("/code/projects/{project_id}/env/{name}")
async def set_env(
    project_id: uuid.UUID, name: str, body: EnvIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    try:
        coding_env.check_name(name)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        if proj is None:
            raise HTTPException(404, "Project not found")
        if await my_role(s, proj.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can look at projects but not change them.")
        row = await s.scalar(
            select(CodeProjectEnv).where(CodeProjectEnv.project_id == project_id, CodeProjectEnv.name == name)
        )
        if row is None:
            count = await s.scalar(
                select(func.count())
                .select_from(CodeProjectEnv)
                .where(CodeProjectEnv.project_id == project_id)
            )
            if count >= coding_env.MAX_VARS:
                raise HTTPException(409, f"A project can have at most {coding_env.MAX_VARS} variables.")
            row = CodeProjectEnv(
                workspace_id=proj.workspace_id, project_id=project_id, name=name, value_enc=b""
            )
            s.add(row)
        row.value_enc = coding_env.seal(project_id, name, body.value)
        row.secret = body.secret
        row.updated_by, row.updated_at = p.user.id, func.now()
        await audit(
            s,
            "coding.env.set",
            actor=p.user.id,
            target_type="code_project",
            target_id=project_id,
            workspace_id=proj.workspace_id,
            ip=client_ip(request),
            name=name,
            secret=body.secret,
        )
        await s.flush()
        await s.refresh(row)
    return env_out(row)


@router.delete("/code/projects/{project_id}/env/{name}", status_code=204)
async def delete_env(
    project_id: uuid.UUID, name: str, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        if proj is None:
            raise HTTPException(404, "Project not found")
        if await my_role(s, proj.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can look at projects but not change them.")
        res = await s.execute(
            delete(CodeProjectEnv).where(CodeProjectEnv.project_id == project_id, CodeProjectEnv.name == name)
        )
        if not res.rowcount:
            raise HTTPException(404, "No such variable")
        await audit(
            s,
            "coding.env.delete",
            actor=p.user.id,
            target_type="code_project",
            target_id=project_id,
            workspace_id=proj.workspace_id,
            ip=client_ip(request),
            name=name,
        )
