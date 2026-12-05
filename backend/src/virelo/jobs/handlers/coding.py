# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code project jobs: set up a new project (empty, from a template, or cloned) and push a branch to GitHub.

Both can take minutes (a large clone, a slow remote), so they run as durable jobs rather than in a request.
All work happens in sandboxd: the project sandbox for local git, a short-lived internet-connected git container
for clone/push (see services/sandboxd/app/manager.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from virelo.db import db_session
from virelo.db.models import User, WorkspaceMember, WorkspaceRole
from virelo.db.models_coding import CodeProject
from virelo.jobs.base import JobContext, JobFailed, job_kind, owned_by_ending_job
from virelo.services import github
from virelo.services.sandbox import SandboxClient, SandboxError, Target


class InitIn(BaseModel):
    project_id: uuid.UUID


class PushIn(BaseModel):
    project_id: uuid.UUID
    branch: str = Field(min_length=1, max_length=200)
    repo: str = Field(min_length=3, max_length=200)


def git_identity(user: User | None) -> dict[str, str]:
    name = (user.name or user.email.split("@", 1)[0]) if user else "Virelo"
    email = user.email if user else "virelo@localhost"
    return {
        "GIT_AUTHOR_NAME": name[:100],
        "GIT_AUTHOR_EMAIL": email[:200],
        "GIT_COMMITTER_NAME": name[:100],
        "GIT_COMMITTER_EMAIL": email[:200],
    }


async def _beating[T](ctx: JobContext, note: str, aw: Awaitable[T]) -> T:
    """Await a long sandboxd call while heartbeating, so the job is not presumed dead."""
    task = asyncio.ensure_future(aw)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=30)
            if done:
                return task.result()
            ctx.heartbeat(note)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


def _tail(text: str, n: int = 1500) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else "…" + text[-n:]


async def _set(project_id: uuid.UUID, **values: Any) -> None:
    async with db_session(is_admin=True) as s:
        p = await s.get(CodeProject, project_id)
        if p is not None:
            for k, v in values.items():
                setattr(p, k, v)


async def _on_init_unsuccessful(inp: InitIn, status: str, error: str) -> None:
    async with db_session(is_admin=True) as s:
        p = await s.get(CodeProject, inp.project_id)
        if p and p.status == "creating" and owned_by_ending_job(p.workspace_id):
            p.status = "failed"
            p.error = (
                "Cancelled." if status == "cancelled" else (error or "Setting up the project failed.")[:2000]
            )


@job_kind(
    "coding.init",
    queue="cpu-default",
    input_model=InitIn,
    timeout_s=1800,
    max_attempts=1,
    about="Set up a code project (empty, template or git clone)",
    on_unsuccessful=_on_init_unsuccessful,
    direct=False,  # started by POST /workspaces/{id}/code/projects, which creates the project row
)
async def init_project(ctx: JobContext, inp: InitIn) -> dict:
    async with db_session(is_admin=True) as s:
        p = await s.get(CodeProject, inp.project_id)
        if p is None or p.workspace_id != ctx.workspace_id:
            raise JobFailed("The project no longer exists.")
        # Only a project that is still being created is set up: running this again on a ready project
        # would commit everyone's uncommitted work as "Initial commit" (and overwrite README.md).
        if p.status != "creating":
            raise JobFailed("This project is already set up.")
        source = dict(p.source or {})
        target = Target(p.id, p.workspace_id, False)
        user = await s.get(User, ctx.user_id) if ctx.user_id else None
        ident = git_identity(user)
    sb = SandboxClient()
    kind = source.get("type", "empty")
    try:
        await ctx.progress(0.05, "starting sandbox")
        if kind == "git":
            token = None
            if source.get("github"):
                if not github.enabled():
                    raise JobFailed("The GitHub integration is switched off on this installation.")
                async with db_session(ctx.user_id) as s:
                    got = await github.get_token(s, ctx.user_id) if ctx.user_id else None
                if not got:
                    raise JobFailed("Connect GitHub first (Settings → GitHub) to clone private repositories.")
                token = got[0]
            await ctx.progress(0.1, "cloning")
            res = await _beating(
                ctx,
                "cloning",
                sb.clone(
                    target,
                    str(source.get("url") or ""),
                    branch=source.get("branch") or None,
                    depth=source.get("depth") or None,
                    token=token,
                ),
            )
            if res.get("exit_code") != 0:
                msg = "The repository could not be cloned."
                if res.get("timed_out"):
                    msg = "Cloning took too long and was stopped."
                raise JobFailed(f"{msg}\n{_tail(res.get('stdout', ''))}")
        else:
            await _beating(ctx, "starting", sb.ensure(target))
            if kind == "template":
                await sb.vfs(target, "template", "--name", str(source.get("template") or ""))
            init = await sb.git(target, "init", "-q", "-b", "main")
            if init.get("exit_code") != 0:
                raise JobFailed(f"git init failed: {_tail(init.get('stderr', ''))}")
            if kind == "empty":
                readme = f"# {source.get('name') or 'New project'}\n".encode()
                await sb.vfs(target, "write", "--path", "README.md", "--size", str(len(readme)), stdin=readme)
            await sb.git(target, "add", "-A")
            commit = await sb.git(target, "commit", "-q", "-m", "Initial commit", env=ident)
            if commit.get("exit_code") != 0:
                raise JobFailed(f"The first commit failed: {_tail(commit.get('stderr', ''))}")
        await ctx.progress(0.9, "reading branch")
        head = await sb.git(target, "rev-parse", "--abbrev-ref", "HEAD")
        branch = (head.get("stdout") or "").strip() or "main"
    except SandboxError as e:
        raise JobFailed(e.message) from e
    await _set(inp.project_id, status="ready", error="", default_branch=branch[:200])
    return {"project_id": str(inp.project_id), "branch": branch}


@job_kind(
    "coding.push",
    queue="cpu-default",
    input_model=PushIn,
    timeout_s=1200,
    max_attempts=1,
    about="Push a project branch to GitHub",
    direct=False,  # started by the project's push endpoint
)
async def push_branch(ctx: JobContext, inp: PushIn) -> dict:
    if not github.enabled():
        raise JobFailed("The GitHub integration is switched off on this installation.")
    if not github.REPO_RE.match(inp.repo):
        raise JobFailed("Invalid repository name.")
    if ctx.user_id is None:
        raise JobFailed("No user for this push.")
    async with db_session(ctx.user_id) as s:
        # Re-checked when the job runs: the user may have lost access since it was queued.
        p = await s.get(CodeProject, inp.project_id)
        role = (
            await s.scalar(
                select(WorkspaceMember.role).where(
                    WorkspaceMember.workspace_id == p.workspace_id, WorkspaceMember.user_id == ctx.user_id
                )
            )
            if p
            else None
        )
        if p is None or role not in (WorkspaceRole.owner, WorkspaceRole.admin, WorkspaceRole.member):
            raise JobFailed("The project no longer exists or you can no longer change it.")
        target = Target(p.id, p.workspace_id, False)
        got = await github.get_token(s, ctx.user_id)
    if not got:
        raise JobFailed("Connect GitHub first (Settings → GitHub).")
    token, _login = got
    await ctx.progress(0.1, "pushing")
    try:
        res = await _beating(
            ctx, "pushing", SandboxClient().push(target, github.clone_url(inp.repo), inp.branch, token=token)
        )
    except SandboxError as e:
        raise JobFailed(e.message) from e
    out = _tail(res.get("stdout", ""), 3000)
    if res.get("exit_code") != 0:
        raise JobFailed(f"The push failed.\n{out}")
    return {"repo": inp.repo, "branch": inp.branch, "output": out}
