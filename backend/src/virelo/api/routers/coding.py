# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding platform: projects, the browser IDE's file/git/command endpoints, the terminal and GitHub.

Access: a project belongs to a workspace. Row-level security hides projects of other workspaces (they answer
404); viewers can read files, diffs and history; members, admins and owners can change files, run commands,
open a terminal and push. Trust settings (internet access, command policy) are changed by workspace owners and
admins only, and internet access also needs the installation administrator's permission
(VIRELO_CODING_ALLOW_NETWORK). Every action that changes something or runs code is audited.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable
from typing import Any, Literal
from urllib.parse import urlparse, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from virelo.api.deps import Principal, client_ip, current_principal, load_principal, rate_limit, valkey
from virelo.api.routers.workspaces import MANAGERS, WRITERS, my_role
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Conversation, Job, WorkspaceRole
from virelo.db.models_coding import DEFAULT_PROJECT_SETTINGS, CodeConversationLink, CodeProject, CodeSession
from virelo.jobs.handlers.coding import git_identity
from virelo.jobs.service import create_job, job_out
from virelo.services import code_search, coding_env, coding_procs, github
from virelo.services import coding as ops
from virelo.services.audit import audit
from virelo.services.coding_sessions import session_target
from virelo.services.sandbox import (
    COMMAND_POLICIES,
    SandboxClient,
    SandboxError,
    Target,
    network_allowed,
    target_for,
)

log = logging.getLogger("virelo.coding")
MAX_TERMINALS_PER_USER = 4

router = APIRouter(tags=["coding"])

COMMAND_RE = r"^[A-Za-z0-9._+-]{1,64}$"


# ---------------------------------------------------------------------------- models


class SourceIn(BaseModel):
    type: Literal["empty", "template", "git"] = "empty"
    template: str | None = Field(default=None, max_length=40)
    url: str | None = Field(default=None, max_length=2000)
    branch: str | None = Field(default=None, max_length=200)
    depth: int | None = Field(default=None, ge=1, le=100000)
    # Clone with the user's GitHub token (private repositories).
    github: bool = False


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    source: SourceIn = Field(default_factory=SourceIn)


class SettingsIn(BaseModel):
    network: bool | None = None
    command_policy: Literal["open", "allowlist", "off"] | None = None
    allowed_commands: list[str] | None = Field(default=None, max_length=100)

    @field_validator("allowed_commands")
    @classmethod
    def _cmds(cls, v: list[str] | None) -> list[str] | None:
        import re

        if v is None:
            return v
        out = []
        for c in v:
            c = c.strip()
            if not re.fullmatch(COMMAND_RE, c):
                raise ValueError(f"{c!r} is not a command name")
            out.append(c)
        return list(dict.fromkeys(out))


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    github_repo: str | None = Field(default=None, max_length=200)
    settings: SettingsIn | None = None


class WriteIn(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    content: str = Field(max_length=ops.MAX_EDITOR_WRITE)
    expect_sha256: str = Field(default="", max_length=64)
    create_only: bool = False


class PathIn(BaseModel):
    path: str = Field(min_length=1, max_length=1024)


class MoveIn(BaseModel):
    src: str = Field(min_length=1, max_length=1024)
    dst: str = Field(min_length=1, max_length=1024)


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    path: str = Field(default="", max_length=1024)
    regex: bool = False
    ignore_case: bool = False
    globs: list[str] = Field(default_factory=list, max_length=10)
    limit: int = Field(default=100, ge=1, le=500)


class AffectedIn(BaseModel):
    paths: list[str] = Field(default_factory=list, max_length=200)
    base: str = Field(default="HEAD", max_length=200)
    depth: int = Field(default=3, ge=1, le=10)


class RunIn(BaseModel):
    command: str = Field(min_length=1, max_length=10_000)
    timeout_s: int = Field(default=120, ge=1, le=1800)


class ProcessIn(BaseModel):
    command: str = Field(min_length=1, max_length=coding_procs.MAX_COMMAND)
    name: str | None = Field(default=None, max_length=coding_procs.MAX_NAME)


class ForwardIn(BaseModel):
    port: int = Field(ge=1, le=65535)


class CommitIn(BaseModel):
    message: str = Field(min_length=1, max_length=5000)
    paths: list[str] | None = Field(default=None, max_length=1000)


class BranchIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    checkout: bool = True
    start: str | None = Field(default=None, max_length=200)


class CheckoutIn(BaseModel):
    branch: str = Field(min_length=1, max_length=200)


class LinkIn(BaseModel):
    project_id: uuid.UUID | None


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=255)


class PushIn(BaseModel):
    branch: str | None = Field(default=None, max_length=200)
    repo: str | None = Field(default=None, max_length=200)


class PullIn(BaseModel):
    title: str = Field(min_length=1, max_length=256)
    body: str = Field(default="", max_length=60_000)
    head: str | None = Field(default=None, max_length=200)
    base: str | None = Field(default=None, max_length=200)
    draft: bool = False


# ---------------------------------------------------------------------------- helpers


def project_out(p: CodeProject) -> dict[str, Any]:
    settings = {**DEFAULT_PROJECT_SETTINGS, **(p.settings or {})}
    src = {k: v for k, v in (p.source or {}).items() if k in ("type", "template", "url", "branch", "github")}
    return {
        "id": str(p.id),
        "workspace_id": str(p.workspace_id),
        "name": p.name,
        "description": p.description,
        "source": src,
        "status": p.status,
        "error": p.error,
        "default_branch": p.default_branch,
        "github_repo": p.github_repo,
        "settings": settings,
        "network_effective": network_allowed(settings),
        "created_by": str(p.created_by) if p.created_by else None,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


async def _load(s, project_id: uuid.UUID, p: Principal) -> tuple[CodeProject, WorkspaceRole]:
    proj = await s.get(CodeProject, project_id)
    if proj is None:
        raise HTTPException(404, "Project not found")
    role = await my_role(s, proj.workspace_id, p.user.id)
    return proj, role


def _need_writer(role: WorkspaceRole) -> None:
    if role not in WRITERS:
        raise HTTPException(403, "Viewers can look at projects but not change them.")


def _need_ready(proj: CodeProject) -> None:
    if proj.status == "creating":
        raise HTTPException(409, "The project is still being set up. Try again in a moment.")
    if proj.status == "failed":
        raise HTTPException(409, f"Setting up this project failed: {proj.error or 'unknown error'}")


async def _target(proj: CodeProject, p: Principal, session: uuid.UUID | None) -> Target:
    """The project's checkout, or with `?session=<id>` that coding session's worktree (docs/CODING_SESSIONS.md).
    The session must belong to the project (checked with the caller's row-level security) and be active."""
    if session is None:
        return target_for(proj)
    async with db_session(p.user.id) as s:
        cs = await s.get(CodeSession, session)
    if cs is None or cs.project_id != proj.id:
        raise HTTPException(404, "Session not found")
    if cs.status != "active":
        raise HTTPException(409, "The session is archived. Restore it first.")
    return session_target(target_for(proj), cs.id)


async def _sb[T](aw: Awaitable[T]) -> T:
    try:
        return await aw
    except SandboxError as e:
        raise HTTPException(e.status, e.message) from e


async def _read_ctx(project_id: uuid.UUID, p: Principal) -> tuple[CodeProject, WorkspaceRole]:
    async with db_session(p.user.id) as s:
        proj, role = await _load(s, project_id, p)
    _need_ready(proj)
    return proj, role


async def _write_ctx(
    project_id: uuid.UUID, p: Principal, request: Request | None, action: str, **details: Any
) -> CodeProject:
    """Load a project for a change: writer role, ready, and audited (in the same transaction)."""
    async with db_session(p.user.id) as s:
        proj, role = await _load(s, project_id, p)
        _need_writer(role)
        _need_ready(proj)
        await audit(
            s,
            action,
            actor=p.user.id,
            target_type="code_project",
            target_id=proj.id,
            workspace_id=proj.workspace_id,
            ip=client_ip(request) if request else "",
            **details,
        )
    return proj


def _validate_git_url(src: SourceIn) -> str:
    url = (src.url or "").strip()
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password or any(c.isspace() for c in url):
        raise HTTPException(422, "Give an https:// repository URL without a user name or password.")
    if src.branch:
        try:
            ops.check_branch(src.branch)
        except SandboxError as e:
            raise HTTPException(422, e.message) from e
    return url


# ---------------------------------------------------------------------------- configuration


@router.get("/code/config")
async def coding_config(p: Principal = Depends(current_principal)) -> dict[str, Any]:
    s = get_settings()
    return {
        "network_allowed": s.coding_allow_network,
        "github_enabled": s.github_enabled,
        "templates": ops.TEMPLATES,
        "command_policies": list(COMMAND_POLICIES),
        "default_settings": DEFAULT_PROJECT_SETTINGS,
    }


# ---------------------------------------------------------------------------- projects


@router.get("/workspaces/{ws_id}/code/projects")
async def list_projects(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.scalars(
                select(CodeProject)
                .where(CodeProject.workspace_id == ws_id)
                .order_by(CodeProject.updated_at.desc())
            )
        ).all()
        return [project_out(r) for r in rows]


@router.post("/workspaces/{ws_id}/code/projects", status_code=201)
async def create_project(
    ws_id: uuid.UUID, body: ProjectIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    src = body.source
    source: dict[str, Any] = {"type": src.type, "name": body.name}
    github_repo = ""
    if src.type == "template":
        if src.template not in ops.TEMPLATE_NAMES:
            raise HTTPException(
                422, f"Unknown template. Choose one of: {', '.join(sorted(ops.TEMPLATE_NAMES))}."
            )
        source["template"] = src.template
    elif src.type == "git":
        url = _validate_git_url(src)
        source.update(url=url, branch=src.branch or "", depth=src.depth, github=src.github)
        github_repo = github.repo_from_url(url) or ""
        if src.github:
            if not github.enabled():
                raise HTTPException(400, "The GitHub integration is switched off on this installation.")
            if not github_repo:
                raise HTTPException(
                    422, "Cloning with your GitHub token needs a https://github.com/owner/repo URL."
                )
    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't create projects.")
        if src.github and not await github.get_credential(s, p.user.id):
            raise HTTPException(400, "Connect GitHub first (Settings → GitHub).")
        count = await s.scalar(
            select(func.count()).select_from(CodeProject).where(CodeProject.workspace_id == ws_id)
        )
        limit = int((p.user.quotas or {}).get("max_code_projects", 50))
        if count >= limit:
            raise HTTPException(
                403, f"A workspace can have at most {limit} code projects on this installation."
            )
        proj = CodeProject(
            workspace_id=ws_id,
            name=body.name.strip(),
            description=body.description,
            source=source,
            status="creating",
            error="",
            default_branch=src.branch or "main",
            github_repo=github_repo,
            settings=dict(DEFAULT_PROJECT_SETTINGS),
            created_by=p.user.id,
        )
        s.add(proj)
        await s.flush()
        await s.refresh(proj)
        await audit(
            s,
            "coding.project.create",
            actor=p.user.id,
            target_type="code_project",
            target_id=proj.id,
            workspace_id=ws_id,
            ip=client_ip(request),
            source=src.type,
            url=source.get("url", ""),
            template=source.get("template", ""),
        )
        pid = proj.id
    try:
        job = await create_job(p.user, ws_id, "coding.init", {"project_id": str(pid)})
    except HTTPException as e:
        async with db_session(p.user.id) as s:
            proj = await s.get(CodeProject, pid)
            if proj:
                proj.status, proj.error = "failed", str(e.detail)[:2000]
        raise
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, pid)
        return {**project_out(proj), "job": job_out(job)}


@router.get("/code/projects/{project_id}")
async def get_project(project_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        proj, role = await _load(s, project_id, p)
        job = await s.scalar(
            select(Job)
            .where(Job.workspace_id == proj.workspace_id, Job.kind.in_(["coding.init", "coding.push"]))
            .where(Job.input["project_id"].astext == str(project_id))
            .order_by(Job.created_at.desc())
            .limit(1)
        )
        return {**project_out(proj), "role": role.value, "last_job": job_out(job) if job else None}


@router.patch("/code/projects/{project_id}")
async def update_project(
    project_id: uuid.UUID, body: ProjectPatch, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    stop_sandbox = False
    async with db_session(p.user.id) as s:
        proj, role = await _load(s, project_id, p)
        _need_writer(role)
        if body.name is not None:
            proj.name = body.name.strip()
        if body.description is not None:
            proj.description = body.description
        if body.github_repo is not None:
            repo = body.github_repo.strip()
            if repo and not github.REPO_RE.match(repo):
                raise HTTPException(422, "Give the GitHub repository as owner/name.")
            proj.github_repo = repo
        if body.settings is not None:
            changes = body.settings.model_dump(exclude_none=True)
            if changes:
                if role not in MANAGERS:
                    raise HTTPException(
                        403, "Only workspace owners and admins can change a project's trust settings."
                    )
                if changes.get("network") and not get_settings().coding_allow_network:
                    raise HTTPException(
                        400,
                        "The administrator has not allowed internet access for code sandboxes on this installation.",
                    )
                current = {**DEFAULT_PROJECT_SETTINGS, **(proj.settings or {})}
                # A stricter command policy must also end terminals that are already open (the terminal is
                # only offered under the "open" policy).
                stop_sandbox = any(
                    k in changes and changes[k] != current.get(k) for k in ("network", "command_policy")
                )
                proj.settings = {**current, **changes}
                await audit(
                    s,
                    "coding.project.settings",
                    actor=p.user.id,
                    target_type="code_project",
                    target_id=proj.id,
                    workspace_id=proj.workspace_id,
                    ip=client_ip(request),
                    changes=changes,
                )
        proj.updated_at = func.now()
        await s.flush()
        await s.refresh(proj)
        out = project_out(proj)
    if stop_sandbox:
        # The next use starts a sandbox with the new settings (open terminals are closed).
        with contextlib.suppress(SandboxError):
            await SandboxClient().stop(project_id)
    return out


@router.delete("/code/projects/{project_id}", status_code=204)
async def delete_project(
    project_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        proj, role = await _load(s, project_id, p)
        if role not in MANAGERS and proj.created_by != p.user.id:
            raise HTTPException(
                403, "Only the project's creator or a workspace owner or admin can delete it."
            )
        if role not in WRITERS:
            raise HTTPException(403, "Viewers can't delete projects.")
    # Files first: if sandboxd is down the project row stays, so nothing is orphaned on disk.
    await _sb(SandboxClient().delete_project(project_id))
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        if proj:
            await audit(
                s,
                "coding.project.delete",
                actor=p.user.id,
                target_type="code_project",
                target_id=project_id,
                workspace_id=proj.workspace_id,
                ip=client_ip(request),
                name=proj.name,
            )
            await s.delete(proj)


# ---------------------------------------------------------------------------- sandbox


@router.get("/code/projects/{project_id}/sandbox")
async def sandbox_status(project_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        await _load(s, project_id, p)
    sb = SandboxClient()
    st = await _sb(sb.status(project_id))
    usage = await _sb(sb.usage(project_id))
    return {"running": bool(st and st.get("running")), "sandbox": st, "usage": usage}


@router.post("/code/projects/{project_id}/sandbox/stop")
async def sandbox_stop(
    project_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        proj, role = await _load(s, project_id, p)
        _need_writer(role)
        await audit(
            s,
            "coding.sandbox.stop",
            actor=p.user.id,
            target_type="code_project",
            target_id=proj.id,
            workspace_id=proj.workspace_id,
            ip=client_ip(request),
        )
    return {"stopped": await _sb(SandboxClient().stop(project_id))}


# ---------------------------------------------------------------------------- files


@router.get("/code/projects/{project_id}/tree")
async def file_tree(
    project_id: uuid.UUID,
    path: str = Query(default="", max_length=1024),
    depth: int = Query(default=6, ge=1, le=12),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj, _ = await _read_ctx(project_id, p)
    return await _sb(ops.tree(SandboxClient(), await _target(proj, p, session), path, depth))


@router.get("/code/projects/{project_id}/file")
async def read_file(
    project_id: uuid.UUID,
    path: str = Query(min_length=1, max_length=1024),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj, _ = await _read_ctx(project_id, p)
    return await _sb(ops.read(SandboxClient(), await _target(proj, p, session), path))


@router.put("/code/projects/{project_id}/file")
async def write_file(
    project_id: uuid.UUID,
    body: WriteIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _write_ctx(project_id, p, request, "coding.file.write", path=body.path[:300])
    return await _sb(
        ops.write(
            SandboxClient(),
            await _target(proj, p, session),
            body.path,
            body.content.encode(),
            expect_sha256=body.expect_sha256,
            create_only=body.create_only,
        )
    )


@router.delete("/code/projects/{project_id}/file")
async def delete_file(
    project_id: uuid.UUID,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
    recursive: bool = False,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _write_ctx(
        project_id, p, request, "coding.file.delete", path=path[:300], recursive=recursive
    )
    return await _sb(ops.delete(SandboxClient(), await _target(proj, p, session), path, recursive))


@router.post("/code/projects/{project_id}/mkdir")
async def make_dir(
    project_id: uuid.UUID,
    body: PathIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _write_ctx(project_id, p, request, "coding.file.mkdir", path=body.path[:300])
    return await _sb(ops.mkdir(SandboxClient(), await _target(proj, p, session), body.path))


@router.post("/code/projects/{project_id}/move")
async def move_path(
    project_id: uuid.UUID,
    body: MoveIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _write_ctx(
        project_id, p, request, "coding.file.move", src=body.src[:300], dst=body.dst[:300]
    )
    return await _sb(ops.move(SandboxClient(), await _target(proj, p, session), body.src, body.dst))


@router.post("/code/projects/{project_id}/search")
async def search_code(
    project_id: uuid.UUID,
    body: SearchIn,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj, _ = await _read_ctx(project_id, p)
    return await _sb(
        ops.search(
            SandboxClient(),
            await _target(proj, p, session),
            body.query,
            path=body.path,
            regex=body.regex,
            ignore_case=body.ignore_case,
            globs=body.globs,
            limit=body.limit,
        )
    )


# ---------------------------------------------------------------------------- code index (docs/CODEBASE_INTELLIGENCE.md)
# Read access is enough: the index is derived data kept in the project's .git/virelo folder.


async def _index_ctx(project_id: uuid.UUID, p: Principal) -> CodeProject:
    await rate_limit(f"code-index:{p.user.id}", 120, 60)
    proj, _ = await _read_ctx(project_id, p)
    return proj


@router.post("/code/projects/{project_id}/index")
async def index_update(
    project_id: uuid.UUID,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    """Bring the code index up to date (only changed files are read again) and report what it holds."""
    proj = await _index_ctx(project_id, p)
    return await _sb(ops.index_update(SandboxClient(), await _target(proj, p, session)))


@router.get("/code/projects/{project_id}/index/map")
async def index_map(
    project_id: uuid.UUID,
    path: str = Query(default="", max_length=1024),
    focus: list[str] = Query(default_factory=list, max_length=20),
    max_chars: int = Query(default=8000, ge=500, le=60_000),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(
        ops.index_map(
            SandboxClient(), await _target(proj, p, session), path=path, focus=focus, max_chars=max_chars
        )
    )


@router.get("/code/projects/{project_id}/index/symbol")
async def index_symbol(
    project_id: uuid.UUID,
    name: str = Query(min_length=1, max_length=200),
    kind: str = Query(default="", max_length=40),
    limit: int = Query(default=50, ge=1, le=500),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(
        ops.index_symbol(SandboxClient(), await _target(proj, p, session), name, kind=kind, limit=limit)
    )


@router.get("/code/projects/{project_id}/index/references")
async def index_refs(
    project_id: uuid.UUID,
    name: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=200, ge=1, le=2000),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(ops.index_refs(SandboxClient(), await _target(proj, p, session), name, limit=limit))


@router.get("/code/projects/{project_id}/index/dependencies")
async def index_deps(
    project_id: uuid.UUID,
    path: str = Query(min_length=1, max_length=1024),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(ops.index_deps(SandboxClient(), await _target(proj, p, session), path))


@router.post("/code/projects/{project_id}/index/affected")
async def index_affected(
    project_id: uuid.UUID,
    body: AffectedIn,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(
        ops.index_affected(
            SandboxClient(),
            await _target(proj, p, session),
            paths=body.paths,
            base=body.base,
            depth=body.depth,
        )
    )


@router.get("/code/projects/{project_id}/index/tests")
async def index_tests(
    project_id: uuid.UUID,
    path: str = Query(min_length=1, max_length=1024),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(ops.index_tests(SandboxClient(), await _target(proj, p, session), path))


@router.get("/code/projects/{project_id}/index/duplicates")
async def index_dupes(
    project_id: uuid.UUID,
    min_lines: int = Query(default=6, ge=3, le=500),
    limit: int = Query(default=50, ge=1, le=500),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(
        ops.index_dupes(SandboxClient(), await _target(proj, p, session), min_lines=min_lines, limit=limit)
    )


@router.get("/code/projects/{project_id}/index/architecture")
async def index_architecture(
    project_id: uuid.UUID,
    depth: int = Query(default=2, ge=1, le=4),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(ops.index_architecture(SandboxClient(), await _target(proj, p, session), depth=depth))


@router.post("/code/projects/{project_id}/index/semantic")
async def index_semantic_sync(
    project_id: uuid.UUID,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    """Embed the files that changed since the last time (for up to a minute); report how far it is."""
    proj = await _index_ctx(project_id, p)
    state = await _sb(
        code_search.sync(SandboxClient(), await _target(proj, p, session), p.user.id, budget_s=60)
    )
    return state.public()


@router.get("/code/projects/{project_id}/index/semantic")
async def index_semantic_search(
    project_id: uuid.UUID,
    q: str = Query(min_length=1, max_length=1000),
    limit: int = Query(default=10, ge=1, le=50),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    """Search the project's code by meaning: embeddings and names combined, then reranked."""
    proj = await _index_ctx(project_id, p)
    return await _sb(
        code_search.search(SandboxClient(), await _target(proj, p, session), p.user.id, q, limit=limit)
    )


@router.get("/code/projects/{project_id}/index/search")
async def index_search(
    project_id: uuid.UUID,
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=30, ge=1, le=200),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _index_ctx(project_id, p)
    return await _sb(ops.index_search(SandboxClient(), await _target(proj, p, session), q, limit=limit))


# ---------------------------------------------------------------------------- commands


@router.post("/code/projects/{project_id}/run")
async def run_command(
    project_id: uuid.UUID,
    body: RunIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    await rate_limit(f"code-run:{p.user.id}", 120, 60)
    proj = await _write_ctx(project_id, p, request, "coding.command.run", command=body.command[:500])
    t = await _target(proj, p, session)
    async with db_session(p.user.id) as s:
        env = await coding_env.load(s, proj.id)
    res = await _sb(
        ops.run_command(
            SandboxClient(),
            t,
            proj.settings,
            body.command,
            timeout_s=body.timeout_s,
            env=env.values,
            mask=env.mask,
        )
    )
    if res.refused:
        raise HTTPException(403, res.refused)
    return res.public()


# ---------------------------------------------------------------------------- background processes and ports


async def _env(proj: CodeProject, p: Principal) -> coding_env.ProjectEnv:
    async with db_session(p.user.id) as s:
        return await coding_env.load(s, proj.id)


@router.get("/code/projects/{project_id}/processes")
async def list_processes(
    project_id: uuid.UUID,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    proj, _ = await _read_ctx(project_id, p)
    t = await _target(proj, p, session)
    env = await _env(proj, p)
    return await _sb(coding_procs.list_processes(SandboxClient(), t, env.mask))


@router.post("/code/projects/{project_id}/processes", status_code=201)
async def start_process(
    project_id: uuid.UUID,
    body: ProcessIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    await rate_limit(f"code-proc:{p.user.id}", 30, 60)
    proj = await _write_ctx(
        project_id,
        p,
        request,
        "coding.process.start",
        command=body.command[:500],
        **({"coding_session": str(session)} if session else {}),
    )
    t = await _target(proj, p, session)
    env = await _env(proj, p)
    return await _sb(
        coding_procs.start(
            SandboxClient(), t, proj.settings, body.command, name=body.name, env=env.values, mask=env.mask
        )
    )


@router.get("/code/projects/{project_id}/processes/{proc_id}/log")
async def process_log(
    project_id: uuid.UUID,
    proc_id: str,
    tail: int = Query(default=coding_procs.DEFAULT_TAIL, ge=1, le=512 * 1024),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj, _ = await _read_ctx(project_id, p)
    t = await _target(proj, p, session)
    env = await _env(proj, p)
    return await _sb(coding_procs.log(SandboxClient(), t, proc_id, tail=tail, mask=env.mask))


@router.post("/code/projects/{project_id}/processes/{proc_id}/stop")
async def stop_process(
    project_id: uuid.UUID,
    proc_id: str,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _write_ctx(project_id, p, request, "coding.process.stop", process=proc_id[:12])
    t = await _target(proj, p, session)
    env = await _env(proj, p)
    return await _sb(coding_procs.stop(SandboxClient(), t, proc_id, env.mask))


@router.get("/code/projects/{project_id}/ports")
async def list_ports(
    project_id: uuid.UUID,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    proj, _ = await _read_ctx(project_id, p)
    t = await _target(proj, p, session)
    env = await _env(proj, p)
    return await _sb(coding_procs.ports(SandboxClient(), t, env.mask))


def _forward_refusal(proj: CodeProject) -> str | None:
    if (proj.settings or {}).get("command_policy", "open") == "off":
        return "Previews need commands to be allowed in this project (Project settings → Commands)."
    return None


@router.post("/code/projects/{project_id}/forward")
async def check_forward(
    project_id: uuid.UUID,
    body: ForwardIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    """Before forwarding a port (`virelo preview`): may this caller, and does something listen there?"""
    proj = await _write_ctx(
        project_id,
        p,
        request,
        "coding.forward.open",
        port=body.port,
        **({"coding_session": str(session)} if session else {}),
    )
    refusal = _forward_refusal(proj)
    if refusal:
        raise HTTPException(403, refusal)
    t = await _target(proj, p, session)
    return await _sb(coding_procs.port_info(SandboxClient(), t, body.port))


# ---------------------------------------------------------------------------- git (local)


@router.get("/code/projects/{project_id}/git/status")
async def git_status(
    project_id: uuid.UUID,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj, _ = await _read_ctx(project_id, p)
    return await _sb(ops.git_status(SandboxClient(), await _target(proj, p, session)))


@router.get("/code/projects/{project_id}/git/diff")
async def git_diff(
    project_id: uuid.UUID,
    path: str = Query(default="", max_length=1024),
    staged: bool = False,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj, _ = await _read_ctx(project_id, p)
    return await _sb(ops.git_diff(SandboxClient(), await _target(proj, p, session), path, staged))


@router.get("/code/projects/{project_id}/git/show")
async def git_show(
    project_id: uuid.UUID,
    path: str = Query(min_length=1, max_length=1024),
    ref: str = Query(default="HEAD", max_length=200),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj, _ = await _read_ctx(project_id, p)
    return await _sb(ops.git_show(SandboxClient(), await _target(proj, p, session), path, ref))


@router.get("/code/projects/{project_id}/git/log")
async def git_log(
    project_id: uuid.UUID,
    limit: int = Query(default=30, ge=1, le=200),
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    proj, _ = await _read_ctx(project_id, p)
    return await _sb(ops.git_log(SandboxClient(), await _target(proj, p, session), limit))


@router.get("/code/projects/{project_id}/git/branches")
async def git_branches(
    project_id: uuid.UUID,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj, _ = await _read_ctx(project_id, p)
    return await _sb(ops.git_branches(SandboxClient(), await _target(proj, p, session)))


@router.post("/code/projects/{project_id}/git/commit")
async def git_commit(
    project_id: uuid.UUID,
    body: CommitIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    proj = await _write_ctx(project_id, p, request, "coding.git.commit", message=body.message[:300])
    return await _sb(
        ops.git_commit(
            SandboxClient(), await _target(proj, p, session), body.message, git_identity(p.user), body.paths
        )
    )


@router.post("/code/projects/{project_id}/git/branch")
async def git_branch(
    project_id: uuid.UUID,
    body: BranchIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    if session is not None and body.checkout:
        raise HTTPException(
            409, "A session stays on its own branch: create the branch without switching to it."
        )
    proj = await _write_ctx(project_id, p, request, "coding.git.branch", branch=body.name)
    return await _sb(
        ops.git_branch(
            SandboxClient(),
            await _target(proj, p, session),
            body.name,
            checkout=body.checkout,
            start=body.start,
        )
    )


@router.post("/code/projects/{project_id}/git/checkout")
async def git_checkout(
    project_id: uuid.UUID,
    body: CheckoutIn,
    request: Request,
    session: uuid.UUID | None = Query(default=None),
    p: Principal = Depends(current_principal),
) -> dict:
    if session is not None:
        raise HTTPException(409, "A session stays on its own branch; start another session for other work.")
    proj = await _write_ctx(project_id, p, request, "coding.git.checkout", branch=body.branch)
    return await _sb(ops.git_checkout(SandboxClient(), await _target(proj, p, session), body.branch))


# ---------------------------------------------------------------------------- conversations


@router.get("/conversations/{conv_id}/project")
async def conversation_project(conv_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        conv = await s.get(Conversation, conv_id)
        if conv is None:
            raise HTTPException(404, "Conversation not found")
        link = await s.get(CodeConversationLink, conv_id)
        proj = await s.get(CodeProject, link.project_id) if link else None
        cs = await s.scalar(select(CodeSession).where(CodeSession.conversation_id == conv_id))
        return {
            "project": project_out(proj) if proj else None,
            "session": {"id": str(cs.id), "title": cs.title, "branch": cs.branch, "status": cs.status}
            if cs
            else None,
        }


@router.put("/conversations/{conv_id}/project")
async def attach_project(
    conv_id: uuid.UUID, body: LinkIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        conv = await s.get(Conversation, conv_id)
        if conv is None:
            raise HTTPException(404, "Conversation not found")
        if await my_role(s, conv.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't change conversations.")
        if await s.scalar(select(CodeSession.id).where(CodeSession.conversation_id == conv_id)):
            raise HTTPException(409, "This conversation is a coding session: it stays on its project.")
        link = await s.get(CodeConversationLink, conv_id)
        proj = None
        if body.project_id is not None:
            proj = await s.get(CodeProject, body.project_id)
            if proj is None or proj.workspace_id != conv.workspace_id:
                raise HTTPException(404, "Project not found in this workspace")
            if link is None:
                s.add(
                    CodeConversationLink(
                        conversation_id=conv_id,
                        workspace_id=conv.workspace_id,
                        project_id=proj.id,
                        created_by=p.user.id,
                    )
                )
            else:
                link.project_id = proj.id
        elif link is not None:
            await s.delete(link)
        await audit(
            s,
            "coding.conversation.attach",
            actor=p.user.id,
            target_type="conversation",
            target_id=conv_id,
            workspace_id=conv.workspace_id,
            ip=client_ip(request),
            project_id=str(body.project_id) if body.project_id else "",
        )
        return {"project": project_out(proj) if proj else None}


# ---------------------------------------------------------------------------- terminal (WebSocket)


def _ws_origin_ok(ws: WebSocket) -> bool:
    """Cross-site WebSocket hijacking guard: browsers always send Origin; it must be this site."""
    if ws.headers.get("authorization", "").startswith("Bearer vk_"):
        return True
    origin = ws.headers.get("origin")
    if not origin:
        return False
    o = urlparse(origin)
    allowed = urlparse(get_settings().public_url)
    host = ws.headers.get("x-forwarded-host") or ws.headers.get("host", "")
    return (o.scheme, o.netloc) == (allowed.scheme, allowed.netloc) or o.netloc == host


async def _ws_fail(ws: WebSocket, code: int, message: str) -> None:
    await ws.accept()
    with contextlib.suppress(Exception):
        await ws.send_text(json.dumps({"type": "error", "message": message}))
        await ws.close(code=code)


@router.websocket("/code/projects/{project_id}/terminal")
async def terminal(
    ws: WebSocket, project_id: uuid.UUID, cols: int = 100, rows: int = 30, session: uuid.UUID | None = None
) -> None:
    if not _ws_origin_ok(ws):
        await _ws_fail(ws, 4403, "Cross-site terminal connections are refused.")
        return
    p = await load_principal(ws)  # type: ignore[arg-type]
    if p is None or not p.mfa_ok:
        await _ws_fail(ws, 4401, "Sign in required.")
        return
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        role = None
        if proj is not None:
            with contextlib.suppress(HTTPException):
                role = await my_role(s, proj.workspace_id, p.user.id)
        if proj is None or role is None:
            await _ws_fail(ws, 4404, "Project not found.")
            return
        if role not in WRITERS:
            await _ws_fail(ws, 4403, "Viewers can't open a terminal.")
            return
        if proj.status != "ready":
            await _ws_fail(ws, 4409, "The project is not ready.")
            return
        policy = (proj.settings or {}).get("command_policy", "open")
        if policy != "open":
            await _ws_fail(
                ws, 4403, "The terminal is only available when the project's command policy is 'open'."
            )
            return
        await audit(
            s,
            "coding.terminal.open",
            actor=p.user.id,
            target_type="code_project",
            target_id=proj.id,
            workspace_id=proj.workspace_id,
            ip=client_ip(ws),  # type: ignore[arg-type]
            **({"coding_session": str(session)} if session else {}),
        )
    try:
        t = await _target(proj, p, session)
    except HTTPException as e:
        await _ws_fail(ws, 4404 if e.status_code == 404 else 4409, str(e.detail))
        return
    async with db_session(p.user.id) as s:
        env = await coding_env.load(s, proj.id)
    # Open terminals keep a sandbox slot busy for hours; a handful per person is plenty.
    session_id = uuid.uuid4().hex
    reg = TerminalRegistry(valkey(), p.user.id)
    if not await reg.open(session_id, t.project_id, SandboxClient()):
        await _ws_fail(
            ws, 4429, f"You already have {MAX_TERMINALS_PER_USER} terminals open. Close one first."
        )
        return
    beat = asyncio.create_task(reg.keep_alive(session_id, t.project_id))
    try:
        await _terminal_session(ws, t, cols, rows, env.values)
    finally:
        beat.cancel()
        await reg.close(session_id)


@router.websocket("/code/projects/{project_id}/forward")
async def forward(
    ws: WebSocket, project_id: uuid.UUID, port: int = 0, session: uuid.UUID | None = None
) -> None:
    """One TCP connection to 127.0.0.1:port in the project's sandbox, as binary WebSocket frames both ways
    (docs/PREVIEWS.md). `virelo preview` opens one per connection a browser makes to the forwarded port."""
    if not _ws_origin_ok(ws):
        await _ws_fail(ws, 4403, "Cross-site connections are refused.")
        return
    if not 1 <= port <= 65535:
        await _ws_fail(ws, 4400, "Give a port between 1 and 65535.")
        return
    p = await load_principal(ws)  # type: ignore[arg-type]
    if p is None or not p.mfa_ok:
        await _ws_fail(ws, 4401, "Sign in required.")
        return
    try:
        await rate_limit(f"code-fwd:{p.user.id}", 600, 60)
    except HTTPException:
        await _ws_fail(ws, 4429, "Too many connections. Slow down a little.")
        return
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        role = None
        if proj is not None:
            with contextlib.suppress(HTTPException):
                role = await my_role(s, proj.workspace_id, p.user.id)
        if proj is None or role is None:
            await _ws_fail(ws, 4404, "Project not found.")
            return
        if role not in WRITERS:
            await _ws_fail(ws, 4403, "Viewers can't open previews.")
            return
        if proj.status != "ready":
            await _ws_fail(ws, 4409, "The project is not ready.")
            return
        refusal = _forward_refusal(proj)
        if refusal:
            await _ws_fail(ws, 4403, refusal)
            return
        # One audit entry per person, project and port an hour, not one per connection.
        first = True
        with contextlib.suppress(Exception):
            first = bool(await valkey().set(f"fwd-audit:{p.user.id}:{proj.id}:{port}", "1", nx=True, ex=3600))
        if first:
            await audit(
                s,
                "coding.forward.open",
                actor=p.user.id,
                target_type="code_project",
                target_id=proj.id,
                workspace_id=proj.workspace_id,
                ip=client_ip(ws),  # type: ignore[arg-type]
                port=port,
                **({"coding_session": str(session)} if session else {}),
            )
    try:
        t = await _target(proj, p, session)
    except HTTPException as e:
        await _ws_fail(ws, 4404 if e.status_code == 404 else 4409, str(e.detail))
        return
    await _relay_session(ws, t, port)


async def _relay_session(ws: WebSocket, t: Target, port: int) -> None:
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException

    sb = SandboxClient()
    await ws.accept()
    try:
        upstream = await connect(
            sb.relay_url(t, port),
            additional_headers=sb.tty_headers(),
            max_size=1 << 20,
            open_timeout=120,
            ping_interval=30,
        )
    except (OSError, WebSocketException, TimeoutError):
        with contextlib.suppress(Exception):
            await ws.send_text(json.dumps({"type": "error", "message": "The sandbox is not reachable."}))
            await ws.close(code=4502)
        return

    async def down() -> None:
        async for msg in upstream:
            if isinstance(msg, bytes):
                await ws.send_bytes(msg)
            else:
                await ws.send_text(msg[:4000])

    async def up() -> None:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes"):
                await upstream.send(msg["bytes"])

    tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(Exception):
            await upstream.close()
        with contextlib.suppress(Exception):
            await ws.close()


class TerminalRegistry:
    """A person's open terminals, one Valkey hash entry per session: {project, seen}.

    A counter (+1 on open, -1 on close) goes stale when the API process dies with terminals open: they never
    count down, and the person is locked out for hours. Instead, every live session refreshes its entry
    (`keep_alive`); entries not refreshed for LEASE_S belong to sessions that died. When the limit is reached,
    the remaining entries are also checked against the sandboxes themselves: a project whose sandbox is gone,
    or has fewer terminals open than entries here, cannot hold them. If Valkey is unavailable, terminals are
    not limited (as before).
    """

    LEASE_S = 120.0
    BEAT_S = 30.0

    def __init__(self, r, user_id: uuid.UUID) -> None:
        self.r = r
        self.key = f"tty-sessions:{user_id}"

    def _entry(self, project_id: uuid.UUID) -> str:
        return json.dumps({"project": str(project_id), "seen": time.time()})

    async def _live(self, sb: SandboxClient | None, own: str) -> dict[str, dict]:
        raw = await self.r.hgetall(self.key)
        now, live, dead = time.time(), {}, []
        for sid, v in raw.items():
            try:
                e = json.loads(v)
                fresh = now - float(e["seen"]) < self.LEASE_S
            except (ValueError, KeyError, TypeError):
                fresh = False
            if fresh:
                live[sid] = e
            else:
                dead.append(sid)
        if sb is not None and len(live) > MAX_TERMINALS_PER_USER:
            dead += await self._not_in_sandboxes(sb, live, own)
        if dead:
            await self.r.hdel(self.key, *dead)
        return {sid: e for sid, e in live.items() if sid not in dead}

    async def _not_in_sandboxes(self, sb: SandboxClient, live: dict[str, dict], own: str) -> list[str]:
        by_project: dict[str, list[str]] = {}
        for sid, e in sorted(live.items(), key=lambda kv: float(kv[1]["seen"]), reverse=True):
            if sid != own:
                by_project.setdefault(str(e.get("project")), []).append(sid)
        gone: list[str] = []
        for project, sids in by_project.items():
            try:
                st = await sb.status(uuid.UUID(project))
            except (ValueError, SandboxError):
                continue  # unknown: keep counting them
            if st is None or not st.get("running"):
                gone += sids
                continue
            n = st.get("terminals", st.get("active_sessions"))
            if isinstance(n, int) and n < len(sids):
                gone += sids[n:]  # the least recently refreshed
        return gone

    async def open(self, session_id: str, project_id: uuid.UUID, sb: SandboxClient) -> bool:
        try:
            await self.r.hset(self.key, session_id, self._entry(project_id))
            await self.r.expire(self.key, 9 * 3600)  # longer than a terminal can live (SANDBOX_TTY_MAX_S)
            live = await self._live(sb, session_id)
        except Exception:
            log.warning("terminal registry unavailable; not limiting terminals", exc_info=True)
            return True
        if len(live) > MAX_TERMINALS_PER_USER:
            await self.close(session_id)
            return False
        return True

    async def keep_alive(self, session_id: str, project_id: uuid.UUID) -> None:
        while True:
            await asyncio.sleep(self.BEAT_S)
            with contextlib.suppress(Exception):
                await self.r.hset(self.key, session_id, self._entry(project_id))
                await self.r.expire(self.key, 9 * 3600)

    async def close(self, session_id: str) -> None:
        with contextlib.suppress(Exception):
            await self.r.hdel(self.key, session_id)


async def _terminal_session(
    ws: WebSocket, t: Target, cols: int, rows: int, env: dict[str, str] | None = None
) -> None:
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException

    sb = SandboxClient()
    await ws.accept()
    try:
        upstream = await connect(
            sb.tty_url(t, max(10, min(cols, 1000)), max(5, min(rows, 500))),
            additional_headers={
                **sb.tty_headers(),
                **({"X-Sandbox-Env": base64.b64encode(json.dumps(env).encode()).decode()} if env else {}),
            },
            max_size=1 << 20,
            open_timeout=120,
            ping_interval=30,
        )
    except (OSError, WebSocketException, TimeoutError):
        with contextlib.suppress(Exception):
            await ws.send_text(json.dumps({"type": "error", "message": "The sandbox is not reachable."}))
            await ws.close(code=4502)
        return

    async def down() -> None:
        async for msg in upstream:
            if isinstance(msg, bytes):
                await ws.send_bytes(msg)
            else:
                await ws.send_text(msg)

    async def up() -> None:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes") is not None:
                await upstream.send(msg["bytes"])
            elif msg.get("text") is not None:
                text = msg["text"]
                if len(text) <= 65536:
                    await upstream.send(text)

    tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(Exception):
            await upstream.close()
        with contextlib.suppress(Exception):
            await ws.close()


# ---------------------------------------------------------------------------- GitHub


def _need_github() -> None:
    if not github.enabled():
        raise HTTPException(400, "The GitHub integration is switched off on this installation.")


async def _gh[T](aw: Awaitable[T]) -> T:
    try:
        return await aw
    except github.GitHubError as e:
        raise HTTPException(e.status, e.message) from e


@router.get("/code/github")
async def github_status(p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        cred = await github.get_credential(s, p.user.id)
    return {
        "enabled": github.enabled(),
        "connected": cred is not None,
        "login": cred.login if cred else None,
        "token_hint": cred.token_hint if cred else None,
        "connected_at": cred.created_at.isoformat() if cred and cred.created_at else None,
        "last_used_at": cred.last_used_at.isoformat() if cred and cred.last_used_at else None,
    }


@router.put("/code/github")
async def github_connect(body: TokenIn, request: Request, p: Principal = Depends(current_principal)) -> dict:
    _need_github()
    await rate_limit(f"gh-connect:{p.user.id}", 10, 600)
    token = body.token.strip()
    if not github.TOKEN_RE.match(token):
        raise HTTPException(422, "That does not look like a GitHub personal access token.")
    login = await _gh(github.whoami(token))
    if not login:
        raise HTTPException(400, "GitHub did not accept the token.")
    async with db_session(p.user.id) as s:
        await github.store_token(s, p.user.id, token, login)
        await audit(
            s,
            "coding.github.connect",
            actor=p.user.id,
            target_type="user",
            target_id=p.user.id,
            ip=client_ip(request),
            login=login,
        )
    return {"enabled": True, "connected": True, "login": login, "token_hint": github.hint(token)}


@router.delete("/code/github", status_code=204)
async def github_disconnect(request: Request, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        cred = await github.get_credential(s, p.user.id)
        if cred:
            await s.delete(cred)
            await audit(
                s,
                "coding.github.disconnect",
                actor=p.user.id,
                target_type="user",
                target_id=p.user.id,
                ip=client_ip(request),
            )


async def _token(p: Principal) -> str:
    _need_github()
    async with db_session(p.user.id) as s:
        got = await github.get_token(s, p.user.id)
    if not got:
        raise HTTPException(400, "Connect GitHub first (Settings → GitHub).")
    return got[0]


@router.get("/code/github/repos")
async def github_repos(
    q: str = Query(default="", max_length=100), p: Principal = Depends(current_principal)
) -> list[dict]:
    token = await _token(p)
    data = await _gh(
        github.request(
            token,
            "GET",
            "/user/repos",
            params={
                "per_page": 100,
                "sort": "updated",
                "affiliation": "owner,collaborator,organization_member",
            },
        )
    )
    out = []
    for r in data or []:
        name = str(r.get("full_name") or "")
        if q and q.lower() not in name.lower():
            continue
        out.append(
            {
                "full_name": name,
                "private": bool(r.get("private")),
                "default_branch": r.get("default_branch"),
                "clone_url": r.get("clone_url"),
                "updated_at": r.get("updated_at"),
                "description": r.get("description") or "",
            }
        )
    return out


async def _project_repo(
    project_id: uuid.UUID, p: Principal, repo: str | None = None
) -> tuple[CodeProject, WorkspaceRole, str]:
    async with db_session(p.user.id) as s:
        proj, role = await _load(s, project_id, p)
    name = (repo or proj.github_repo or "").strip()
    if not name or not github.REPO_RE.match(name):
        raise HTTPException(400, "Link the project to a GitHub repository (owner/name) first.")
    return proj, role, name


@router.post("/code/projects/{project_id}/github/push", status_code=202)
async def github_push(
    project_id: uuid.UUID, body: PushIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    _need_github()
    proj, role, repo = await _project_repo(project_id, p, body.repo)
    _need_writer(role)
    _need_ready(proj)
    await _token(p)
    branch = body.branch
    if not branch:
        branch = (await _sb(ops.git_branches(SandboxClient(), target_for(proj))))["current"]
    try:
        ops.check_branch(branch or "")
    except SandboxError as e:
        raise HTTPException(400, e.message) from e
    async with db_session(p.user.id) as s:
        await audit(
            s,
            "coding.github.push",
            actor=p.user.id,
            target_type="code_project",
            target_id=proj.id,
            workspace_id=proj.workspace_id,
            ip=client_ip(request),
            repo=repo,
            branch=branch,
        )
    job = await create_job(
        p.user, proj.workspace_id, "coding.push", {"project_id": str(proj.id), "branch": branch, "repo": repo}
    )
    return {"job": job_out(job), "repo": repo, "branch": branch}


@router.get("/code/projects/{project_id}/github/pulls")
async def github_pulls(
    project_id: uuid.UUID,
    state: Literal["open", "closed", "all"] = "open",
    p: Principal = Depends(current_principal),
) -> list[dict]:
    _need_github()
    _, _, repo = await _project_repo(project_id, p)
    token = await _token(p)
    data = await _gh(
        github.request(token, "GET", f"/repos/{repo}/pulls", params={"state": state, "per_page": 50})
    )
    return [github.pr_out(x) for x in data or []]


@router.post("/code/projects/{project_id}/github/pulls", status_code=201)
async def github_create_pull(
    project_id: uuid.UUID, body: PullIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    _need_github()
    proj, role, repo = await _project_repo(project_id, p)
    _need_writer(role)
    token = await _token(p)
    head = body.head or (await _sb(ops.git_branches(SandboxClient(), target_for(proj))))["current"]
    base = body.base
    if not base:
        info = await _gh(github.request(token, "GET", f"/repos/{repo}"))
        base = str((info or {}).get("default_branch") or proj.default_branch or "main")
    try:
        ops.check_branch(head or "")
        ops.check_branch(base)
    except SandboxError as e:
        raise HTTPException(400, e.message) from e
    if head == base:
        raise HTTPException(400, "Choose a branch other than the base branch for the pull request.")
    pr = await _gh(
        github.request(
            token,
            "POST",
            f"/repos/{repo}/pulls",
            json_body={
                "title": body.title,
                "body": body.body,
                "head": head,
                "base": base,
                "draft": body.draft,
            },
        )
    )
    async with db_session(p.user.id) as s:
        await audit(
            s,
            "coding.github.pull_request",
            actor=p.user.id,
            target_type="code_project",
            target_id=proj.id,
            workspace_id=proj.workspace_id,
            ip=client_ip(request),
            repo=repo,
            number=(pr or {}).get("number"),
        )
    return github.pr_out(pr or {})
