# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding teams (docs/CODING_TEAMS.md): several coding agents working on one goal.

A team splits a goal into tasks (planned by a model, or given by the caller). Each task runs in its own coding
session and branch; the tasks' changes are reviewed and merged into the team's integration branch, then QA runs
there. The run is a durable `coding.team` job that works as the person who started the team.

Access follows the project: members read, owners/admins/members change. Every change is audited.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, select

from virelo.api.deps import Principal, client_ip, current_principal, rate_limit
from virelo.api.routers import chat
from virelo.api.routers.coding import _need_ready, _need_writer, _sb
from virelo.api.routers.coding_sessions import _latest_run, _stop
from virelo.api.routers.workspaces import my_role
from virelo.db import db_session
from virelo.db.models import Job, Run
from virelo.db.models_coding import CodeProject, CodeSession, CodeTeam, CodeTeamTask
from virelo.jobs.service import ACTIVE as JOB_ACTIVE
from virelo.jobs.service import create_job
from virelo.services import coding as ops
from virelo.services import coding_teams as teams
from virelo.services.audit import audit
from virelo.services.sandbox import SandboxClient, SandboxError, target_for

router = APIRouter(tags=["coding"])

MAX_ACTIVE_TEAMS = 2  # per project, planning or running: each runs several agents at once
LIVE = ("planning", "running")
DONE_TASK = ("merged",)
STOPPED_TASK = ("failed", "blocked", "cancelled")


# ---------------------------------------------------------------------------- output


def task_out(t: CodeTeamTask, *, run: Run | None = None) -> dict[str, Any]:
    return {
        "id": str(t.id),
        "key": t.key,
        "position": t.position,
        "role": t.role,
        "title": t.title,
        "instructions": t.instructions,
        "acceptance": t.acceptance,
        "owns": list(t.owns),
        "depends_on": list(t.depends_on),
        "status": t.status,
        "session_id": str(t.session_id) if t.session_id else None,
        "run_id": str(t.run_id) if t.run_id else None,
        "latest_run": chat.run_out(run) if run else None,
        "rounds": t.rounds,
        "retries": t.retries,
        "attempts": t.attempts,
        "candidates": list(t.candidates or []),
        "changed": list(t.changed),
        "violations": list(t.violations),
        "review": dict(t.review or {}),
        "result": t.result,
        "merged_commit": t.merged_commit,
        "error": t.error,
        "started_at": t.started_at.isoformat() if t.started_at else None,
        "finished_at": t.finished_at.isoformat() if t.finished_at else None,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
    }


def team_out(team: CodeTeam, *, counts: dict[str, int] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(team.id),
        "workspace_id": str(team.workspace_id),
        "project_id": str(team.project_id),
        "title": team.title,
        "goal": team.goal,
        "base_branch": team.base_branch,
        "branch": team.branch,
        "base_commit": team.base_commit,
        "status": team.status,
        "max_parallel": team.max_parallel,
        "review": team.review,
        "qa_command": team.qa_command,
        "integration_session_id": str(team.integration_session_id) if team.integration_session_id else None,
        "job_id": str(team.job_id) if team.job_id else None,
        "warnings": list(team.warnings or []),
        "qa": dict(team.qa or {}),
        "models": dict(team.models or {}),
        "merge": dict(team.merge or {}),
        "note": team.note,
        "error": team.error,
        "created_by": str(team.created_by) if team.created_by else None,
        "created_at": team.created_at.isoformat() if team.created_at else None,
        "updated_at": team.updated_at.isoformat() if team.updated_at else None,
        "finished_at": team.finished_at.isoformat() if team.finished_at else None,
    }
    if counts is not None:
        out["task_counts"] = counts
    return out


# ---------------------------------------------------------------------------- helpers


def _slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:30].strip("-")
    return s or "team"


def _check_tasks(tasks: list[teams.TaskIn]) -> list[str]:
    try:
        return teams.check_plan(tasks)
    except teams.PlanError as e:
        raise HTTPException(422, str(e)) from e


async def _project_files(proj: CodeProject) -> list[str]:
    """The project's files (for plan warnings about files no task owns); empty if the sandbox can't say."""
    try:
        tree = await ops.tree(SandboxClient(), target_for(proj), "", 8, limit=3000)
    except SandboxError:
        return []
    return [e["path"] for e in tree.get("entries", []) if e.get("type") == "file"]


async def _team_ctx(
    team_id: uuid.UUID, p: Principal, request: Request | None, action: str, **details: Any
) -> tuple[CodeTeam, CodeProject]:
    """Load a team for a change (writer, project ready), audited."""
    async with db_session(p.user.id) as s:
        team = await s.get(CodeTeam, team_id)
        if team is None:
            raise HTTPException(404, "Team not found")
        proj = await s.get(CodeProject, team.project_id)
        if proj is None:
            raise HTTPException(404, "Team not found")
        _need_writer(await my_role(s, team.workspace_id, p.user.id))
        _need_ready(proj)
        await audit(
            s,
            action,
            actor=p.user.id,
            target_type="code_team",
            target_id=team.id,
            workspace_id=team.workspace_id,
            ip=client_ip(request) if request else "",
            project=str(proj.id),
            **details,
        )
        s.expunge(team)
        s.expunge(proj)
    return team, proj


async def _job_active(s, job_id: uuid.UUID | None) -> bool:
    if job_id is None:
        return False
    status = await s.scalar(select(Job.status).where(Job.id == job_id))
    return status in JOB_ACTIVE


async def _run(p: Principal, team_id: uuid.UUID, *, status: str, **values: Any) -> CodeTeam:
    """Set the team to `status` (planning or running) and start its job. One job runs a team: the team records
    the job's id, and a job that finds another id there stops (an older job that was ending hands over)."""
    async with db_session(p.user.id) as s:
        team = await s.get(CodeTeam, team_id, with_for_update=True)
        if team is None:
            raise HTTPException(404, "Team not found")
        if team.status in LIVE and await _job_active(s, team.job_id):
            raise HTTPException(409, "The team is already running.")
        active = await s.scalar(
            select(func.count())
            .select_from(CodeTeam)
            .where(CodeTeam.project_id == team.project_id, CodeTeam.status.in_(LIVE), CodeTeam.id != team.id)
        )
        if active >= MAX_ACTIVE_TEAMS:
            raise HTTPException(
                409, f"This project already has {active} teams at work. Wait for one, or cancel it."
            )
        before = {"status": team.status, "job_id": team.job_id, **{k: getattr(team, k) for k in values}}
        # No job id until the job exists: a job that starts first waits for it.
        team.status, team.job_id, team.error, team.finished_at = status, None, "", None
        for k, v in values.items():
            setattr(team, k, v)
        team.updated_at = func.now()
        ws = team.workspace_id
    try:
        job = await create_job(
            p.user, ws, "coding.team", {"team_id": str(team_id), "start": status == "running"}
        )
    except HTTPException:
        async with db_session(p.user.id) as s:
            team = await s.get(CodeTeam, team_id)
            if team is not None:
                for k, v in before.items():
                    setattr(team, k, v)
        raise
    async with db_session(p.user.id) as s:
        team = await s.get(CodeTeam, team_id)
        team.job_id = job.id
        await s.flush()
        await s.refresh(team)
        s.expunge(team)
    return team


async def _tasks(s, team_id: uuid.UUID) -> list[CodeTeamTask]:
    return list(
        (
            await s.scalars(
                select(CodeTeamTask).where(CodeTeamTask.team_id == team_id).order_by(CodeTeamTask.position)
            )
        ).all()
    )


def _models_shape(v: dict[str, str]) -> dict[str, str]:
    out = {}
    for k, val in (v or {}).items():
        k, val = str(k).strip().lower(), str(val).strip()
        if k not in teams.MODEL_KEYS:
            raise ValueError(f"{k!r} is not one of {', '.join(teams.MODEL_KEYS)}")
        if not val or val == "default":
            continue
        if val != "local":
            try:
                val = str(uuid.UUID(val))
            except ValueError as e:
                raise ValueError(f"{k}: give 'local', 'default' or a model id") from e
        out[k] = val
    return out


async def _check_models(s, workspace_id: uuid.UUID, user_id: uuid.UUID, models: dict[str, str]) -> None:
    """Every external model must be usable in the workspace, and the user must have confirmed once that
    messages then leave the server (as in a conversation): a team cannot wait for that later."""
    from virelo.byok.errors import ExternalModelUnavailable
    from virelo.byok.service import has_acknowledged, resolve_model

    external = {k: v for k, v in models.items() if v != "local"}
    for k, v in external.items():
        try:
            await resolve_model(s, workspace_id, v, source="agent")
        except ExternalModelUnavailable as e:
            raise HTTPException(409, f"The {k} model: {e}") from e
    if external and not await has_acknowledged(s, user_id):
        raise HTTPException(
            409,
            {
                "code": "external_ai_ack_required",
                "message": "Some roles use external models: the agents' messages, the project's code they read "
                "and tool results are sent to those providers. Confirm once that you understand this "
                "(PUT /external-ai/acknowledgement), then try again.",
            },
        )


def _replace_tasks(s, team: CodeTeam, tasks: list[teams.TaskIn]) -> None:
    for i, t in enumerate(tasks):
        s.add(CodeTeamTask(workspace_id=team.workspace_id, team_id=team.id, position=i, **t.model_dump()))


# ---------------------------------------------------------------------------- create, list, show


class TeamIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    goal: str = Field(min_length=1, max_length=50_000)
    base_branch: str | None = Field(default=None, max_length=200)
    # The tasks; when left out, a planner model splits the goal into tasks.
    tasks: list[teams.TaskIn] | None = Field(default=None, max_length=teams.MAX_TASKS)
    max_parallel: int = Field(default=2, ge=1, le=teams.MAX_PARALLEL)
    review: bool = True
    qa_command: str = Field(default="", max_length=2000)
    # The model of each role, the planner, the reviewer (who also chooses between attempts) and the integration
    # session: "local" or an external model id of the workspace. Roles left out use the workspace's default.
    models: dict[str, str] = Field(default_factory=dict, max_length=len(teams.MODEL_KEYS))
    # Start at once (after planning, when there are no tasks). False: plan (or take the tasks) and wait for
    # POST /start, so the plan can be read and changed first.
    start: bool = True

    @field_validator("title", "goal", "qa_command")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("title", "goal")
    @classmethod
    def _required(cls, v: str) -> str:
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("models")
    @classmethod
    def _models(cls, v: dict[str, str]) -> dict[str, str]:
        return _models_shape(v)


@router.post("/code/projects/{project_id}/teams", status_code=201)
async def create_team(
    project_id: uuid.UUID, body: TeamIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    await rate_limit(f"code-team:{p.user.id}", 20, 3600)
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        if proj is None:
            raise HTTPException(404, "Project not found")
        _need_writer(await my_role(s, proj.workspace_id, p.user.id))
        _need_ready(proj)
        await _check_models(s, proj.workspace_id, p.user.id, body.models)
    warnings: list[str] = []
    if body.tasks is not None:
        if not body.tasks:
            raise HTTPException(422, "Give at least one task, or leave `tasks` out to have them planned.")
        _check_tasks(body.tasks)
        warnings = teams.check_plan(body.tasks, await _project_files(proj))
    base = body.base_branch or (await _sb(ops.git_branches(SandboxClient(), target_for(proj))))["current"]
    if not base:
        raise HTTPException(409, "The project's checkout is not on a branch: choose the base branch.")
    tid = uuid.uuid4()
    branch = f"virelo/team-{_slug(body.title)}-{tid.hex[:6]}"
    try:
        ops.check_branch(base)
        ops.check_branch(branch)
    except SandboxError as e:
        raise HTTPException(400, e.message) from e
    async with db_session(p.user.id) as s:
        team = CodeTeam(
            id=tid,
            workspace_id=proj.workspace_id,
            project_id=proj.id,
            title=body.title,
            goal=body.goal,
            base_branch=base,
            branch=branch,
            status="planned" if body.tasks else "planning",
            max_parallel=body.max_parallel,
            review=body.review,
            qa_command=body.qa_command,
            models=body.models,
            warnings=warnings,
            created_by=p.user.id,
        )
        s.add(team)
        await s.flush()
        if body.tasks:
            _replace_tasks(s, team, body.tasks)
        await audit(
            s,
            "coding.team.create",
            actor=p.user.id,
            target_type="code_team",
            target_id=tid,
            workspace_id=proj.workspace_id,
            ip=client_ip(request),
            project=str(proj.id),
            branch=branch,
            base=base,
            tasks=len(body.tasks or []),
            models=body.models,
        )
    if body.tasks is None or body.start:
        try:
            team = await _run(p, tid, status="planning" if body.tasks is None else "running")
        except HTTPException:
            async with db_session(p.user.id) as s:  # nothing ran yet: don't leave a team that never starts
                await s.execute(delete(CodeTeam).where(CodeTeam.id == tid))
            raise
    return await get_team(tid, p)


@router.get("/code/projects/{project_id}/teams")
async def list_teams(
    project_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    """The project's teams, most recently changed first, with how many tasks are in each state."""
    async with db_session(p.user.id) as s:
        proj = await s.get(CodeProject, project_id)
        if proj is None:
            raise HTTPException(404, "Project not found")
        rows = (
            await s.scalars(
                select(CodeTeam)
                .where(CodeTeam.project_id == project_id)
                .order_by(CodeTeam.updated_at.desc())
                .limit(limit)
            )
        ).all()
        counts: dict[uuid.UUID, dict[str, int]] = {}
        if rows:
            for team_id, status, n in (
                await s.execute(
                    select(CodeTeamTask.team_id, CodeTeamTask.status, func.count())
                    .where(CodeTeamTask.team_id.in_([t.id for t in rows]))
                    .group_by(CodeTeamTask.team_id, CodeTeamTask.status)
                )
            ).all():
                counts.setdefault(team_id, {})[status] = int(n)
        return [team_out(t, counts=counts.get(t.id, {})) for t in rows]


@router.get("/code/teams/{team_id}")
async def get_team(team_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    """A team with its tasks; each task with its session's latest turn."""
    async with db_session(p.user.id) as s:
        team = await s.get(CodeTeam, team_id)
        if team is None:
            raise HTTPException(404, "Team not found")
        tasks = await _tasks(s, team_id)
        sessions: dict[uuid.UUID, CodeSession] = {}
        ids = [t.session_id for t in tasks if t.session_id]
        if team.integration_session_id:
            ids.append(team.integration_session_id)
        if ids:
            for cs in (await s.scalars(select(CodeSession).where(CodeSession.id.in_(ids)))).all():
                sessions[cs.id] = cs
        out_tasks = []
        for t in tasks:
            cs = sessions.get(t.session_id) if t.session_id else None
            run = await _latest_run(s, cs.conversation_id) if cs else None
            out_tasks.append({**task_out(t, run=run), "branch": cs.branch if cs else None})
        integ = sessions.get(team.integration_session_id) if team.integration_session_id else None
        integ_run = await _latest_run(s, integ.conversation_id) if integ else None
        counts: dict[str, int] = {}
        for t in tasks:
            counts[t.status] = counts.get(t.status, 0) + 1
        return {
            **team_out(team, counts=counts),
            "tasks": out_tasks,
            "integration_run": chat.run_out(integ_run) if integ_run else None,
        }


# ---------------------------------------------------------------------------- change the plan, run


class TasksIn(BaseModel):
    tasks: list[teams.TaskIn] = Field(min_length=1, max_length=teams.MAX_TASKS)


@router.put("/code/teams/{team_id}/tasks")
async def replace_tasks(
    team_id: uuid.UUID, body: TasksIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Replace the plan before the team starts (or after planning failed)."""
    _check_tasks(body.tasks)
    team, proj = await _team_ctx(team_id, p, request, "coding.team.plan", tasks=len(body.tasks))
    warnings = teams.check_plan(body.tasks, await _project_files(proj))
    async with db_session(p.user.id) as s:
        team = await s.get(CodeTeam, team_id, with_for_update=True)
        started = any(t.session_id for t in await _tasks(s, team_id))
        if team.status not in ("planned", "failed") or started:
            raise HTTPException(409, "The plan can only be changed before the team starts.")
        await s.execute(delete(CodeTeamTask).where(CodeTeamTask.team_id == team_id))
        await s.flush()
        _replace_tasks(s, team, body.tasks)
        team.status, team.warnings, team.error, team.updated_at = "planned", warnings, "", func.now()
    return await get_team(team_id, p)


@router.post("/code/teams/{team_id}/start")
async def start(team_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    """Start a planned team, or carry on with one that needs attention (after retrying or approving tasks)."""
    await rate_limit(f"code-team:{p.user.id}", 20, 3600)
    team, _ = await _team_ctx(team_id, p, request, "coding.team.start")
    async with db_session(p.user.id) as s:
        tasks = await _tasks(s, team_id)
    if team.status not in ("planned", "needs_attention", "failed"):
        raise HTTPException(409, f"The team is {team.status}.")
    if not tasks:
        raise HTTPException(409, "The team has no tasks: give it tasks first (PUT /code/teams/{id}/tasks).")
    await _run(p, team_id, status="running", note="")
    return await get_team(team_id, p)


@router.post("/code/teams/{team_id}/cancel")
async def cancel(team_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    """Stop the team: its job, the agents' turns, and the tasks that had not finished. Branches and sessions
    stay, with whatever was done."""
    team, _ = await _team_ctx(team_id, p, request, "coding.team.cancel")
    if team.status in ("done", "cancelled"):
        return await get_team(team_id, p)
    async with db_session(p.user.id) as s:
        t = await s.get(CodeTeam, team_id, with_for_update=True)
        t.status, t.finished_at, t.updated_at = "cancelled", func.now(), func.now()
        job_id = t.job_id
        tasks = await _tasks(s, team_id)
        for task in tasks:
            if task.status not in DONE_TASK + STOPPED_TASK:
                task.status, task.finished_at, task.updated_at = "cancelled", func.now(), func.now()
        sids = [x.session_id for x in tasks if x.session_id] + (
            [t.integration_session_id] if t.integration_session_id else []
        )
        sessions = (
            (await s.scalars(select(CodeSession).where(CodeSession.id.in_(sids)))).all() if sids else []
        )
        for cs in sessions:
            s.expunge(cs)
        active = await _job_active(s, job_id)
    if active and job_id is not None:
        from virelo.api.routers.jobs import cancel as cancel_job

        try:
            await cancel_job(job_id, p)
        except HTTPException:
            pass  # the job sees the team is cancelled and ends on its next step anyway
    stopped = 0
    for cs in sessions:
        if await _stop(p, cs):
            stopped += 1
    return {**(await get_team(team_id, p)), "stopped_turns": stopped}


@router.post("/code/teams/{team_id}/qa")
async def rerun_qa(team_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    """Run QA again (after fixing things in the integration session)."""
    await rate_limit(f"code-team:{p.user.id}", 20, 3600)
    team, _ = await _team_ctx(team_id, p, request, "coding.team.qa.rerun")
    async with db_session(p.user.id) as s:
        tasks = await _tasks(s, team_id)
    if team.status not in ("needs_attention", "done", "failed"):
        raise HTTPException(409, f"The team is {team.status}.")
    if not tasks or any(t.status != "merged" for t in tasks):
        raise HTTPException(409, "QA runs once every task is merged.")
    await _run(p, team_id, status="running", qa={}, note="")
    return await get_team(team_id, p)


class RetryIn(BaseModel):
    # Extra instructions for the new attempt, added to the task's own.
    instructions: str | None = Field(default=None, max_length=20_000)
    start: bool = True  # carry on with the team at once


async def _task_ctx(
    team_id: uuid.UUID, key: str, p: Principal, request: Request, action: str
) -> tuple[CodeTeam, CodeTeamTask]:
    team, _ = await _team_ctx(team_id, p, request, action, task=key)
    async with db_session(p.user.id) as s:
        task = await s.scalar(
            select(CodeTeamTask).where(CodeTeamTask.team_id == team_id, CodeTeamTask.key == key)
        )
        if task is None:
            raise HTTPException(404, "Task not found")
        s.expunge(task)
    if team.status == "cancelled":
        raise HTTPException(409, "The team was cancelled.")
    return team, task


async def _carry_on(p: Principal, team: CodeTeam, start: bool) -> None:
    if not start:
        return
    async with db_session(p.user.id) as s:
        t = await s.get(CodeTeam, team.id)
        running = t.status in LIVE and await _job_active(s, t.job_id)
    if not running:
        await _run(p, team.id, status="running", note="")


@router.post("/code/teams/{team_id}/tasks/{key}/retry")
async def retry_task(
    team_id: uuid.UUID,
    key: str,
    request: Request,
    body: RetryIn | None = None,
    p: Principal = Depends(current_principal),
) -> dict:
    """Run a task that failed, was blocked or cancelled again, from the start: a new session on the team's
    branch (the old one stays, to look at). Tasks blocked by it are unblocked."""
    body = body or RetryIn()
    team, task = await _task_ctx(team_id, key, p, request, "coding.team.task.retry")
    if task.status not in STOPPED_TASK:
        raise HTTPException(
            409, f"The task is {task.status}: only failed, blocked or cancelled tasks are retried."
        )
    async with db_session(p.user.id) as s:
        t = await s.get(CodeTeamTask, task.id, with_for_update=True)
        if t.status not in STOPPED_TASK:
            raise HTTPException(409, f"The task is {t.status}.")
        extra = (body.instructions or "").strip()
        if extra:
            t.instructions = f"{t.instructions}\n\nFor this attempt: {extra}"[:30_000]
        t.status, t.session_id, t.run_id, t.rounds, t.retries = "pending", None, None, 0, 0
        t.candidates = []
        t.changed, t.violations, t.review, t.result, t.error = [], [], {}, "", ""
        t.started_at = t.finished_at = None
        t.updated_at = func.now()
        for other in await _tasks(s, team_id):  # the engine blocks them again if they still can't start
            if other.status == "blocked":
                other.status, other.error, other.finished_at, other.updated_at = (
                    "pending",
                    "",
                    None,
                    func.now(),
                )
    await _carry_on(p, team, body.start)
    return await get_team(team_id, p)


class ApproveIn(BaseModel):
    start: bool = True


@router.post("/code/teams/{team_id}/tasks/{key}/approve")
async def approve_task(
    team_id: uuid.UUID,
    key: str,
    request: Request,
    body: ApproveIn | None = None,
    p: Principal = Depends(current_principal),
) -> dict:
    """Approve a task's changes yourself (the reviewer did not, or it changed files outside what it owns): the
    team merges its branch as it is."""
    body = body or ApproveIn()
    team, task = await _task_ctx(team_id, key, p, request, "coding.team.task.approve")
    if task.status != "failed" or task.session_id is None:
        raise HTTPException(409, "Only a failed task whose agent worked in a session can be approved.")
    async with db_session(p.user.id) as s:
        cs = await s.get(CodeSession, task.session_id)
        if cs is None or cs.status != "active":
            raise HTTPException(409, "The task's session was archived or deleted.")
        run = await _latest_run(s, cs.conversation_id)
        if run is not None and run.status in chat.ACTIVE:
            raise HTTPException(409, "The task's agent is still working.")
        t = await s.get(CodeTeamTask, task.id, with_for_update=True)
        if t.status != "failed":
            raise HTTPException(409, f"The task is {t.status}.")
        t.status, t.error, t.finished_at, t.updated_at = "approved", "", None, func.now()
        t.review = {**(t.review or {}), "approved_by": str(p.user.id)}
        for other in await _tasks(s, team_id):
            if other.status == "blocked":
                other.status, other.error, other.updated_at = "pending", "", func.now()
    await _carry_on(p, team, body.start)
    return await get_team(team_id, p)


class ModelsIn(BaseModel):
    models: dict[str, str] = Field(default_factory=dict, max_length=len(teams.MODEL_KEYS))

    @field_validator("models")
    @classmethod
    def _models(cls, v: dict[str, str]) -> dict[str, str]:
        return _models_shape(v)


@router.put("/code/teams/{team_id}/models")
async def set_models(
    team_id: uuid.UUID, body: ModelsIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Choose the models of the roles while the team is not at work. New sessions use them; a session that
    already exists keeps its own (change it in the session)."""
    team, _ = await _team_ctx(team_id, p, request, "coding.team.models", models=body.models)
    async with db_session(p.user.id) as s:
        await _check_models(s, team.workspace_id, p.user.id, body.models)
        t = await s.get(CodeTeam, team_id, with_for_update=True)
        if t.status in LIVE and await _job_active(s, t.job_id):
            raise HTTPException(409, "The team is at work: change its models when it stops.")
        t.models, t.updated_at = body.models, func.now()
    return await get_team(team_id, p)


class MergeIn(BaseModel):
    # Your branch: the team's base branch when left out.
    into: str | None = Field(default=None, max_length=200)
    # merge: a merge commit that keeps the tasks' history; squash: one commit with all the changes.
    strategy: str = Field(default="merge", pattern="^(merge|squash)$")
    message: str | None = Field(default=None, max_length=5000)
    # Merge a team whose QA did not pass (or that stopped with tasks unfinished) anyway.
    force: bool = False


@router.post("/code/teams/{team_id}/merge")
async def merge_team(
    team_id: uuid.UUID, body: MergeIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Merge the team's branch into yours. In the project's checkout when it is on that branch (only if it has no
    uncommitted changes), else without touching the checkout. A conflict changes nothing: resolve it in the
    team's integration session (merge your branch into the team's there), then merge again."""
    await rate_limit(f"code-team:{p.user.id}", 20, 3600)
    into = (body.into or "").strip()
    team, proj = await _team_ctx(
        team_id, p, request, "coding.team.merge_into", into=into, strategy=body.strategy, force=body.force
    )
    into = into or team.base_branch
    try:
        ops.check_branch(into)
    except SandboxError as e:
        raise HTTPException(400, e.message) from e
    async with db_session(p.user.id) as s:
        t = await s.get(CodeTeam, team_id)
        running = t.status in LIVE and await _job_active(s, t.job_id)
    if running:
        raise HTTPException(409, "The team is at work: wait for it to finish, or cancel it.")
    if team.status != "done" and not body.force:
        raise HTTPException(
            409,
            {
                "code": "not_done",
                "message": f"The team is {team.status}, not done (QA did not pass or tasks are unfinished). "
                "Merge anyway with force.",
            },
        )
    sb = SandboxClient()
    main = target_for(proj)
    head = await teams.head(sb, main, team.branch)
    if not head:
        raise HTTPException(409, f"The team's branch {team.branch} is gone.")
    done = team.merge or {}
    if done.get("team_commit") == head and done.get("into") == into:
        raise HTTPException(409, {"code": "merged", "message": f"This team was already merged into {into}."})
    from virelo.jobs.handlers.coding import git_identity

    message = (body.message or "").strip() or (
        f"{'Merge' if body.strategy == 'merge' else 'Squash'} team {team.title}\n\n{teams.clip(team.goal, 2000)}"
    )
    try:
        sha = await teams.merge_into(
            sb, main, branch=team.branch, into=into, strategy=body.strategy, message=message,
            identity=git_identity(p.user),
        )  # fmt: skip
    except SandboxError as e:
        raise HTTPException(e.status or 409, {"code": e.code or "merge_failed", "message": e.message}) from e
    record = {
        "into": into, "strategy": body.strategy, "commit": sha, "team_commit": head,
        "by": str(p.user.id), "at": datetime.now(UTC).isoformat(), "forced": body.force,
    }  # fmt: skip
    async with db_session(p.user.id) as s:
        t = await s.get(CodeTeam, team_id, with_for_update=True)
        t.merge, t.updated_at = record, func.now()
        await audit(
            s, "coding.team.merged", actor=p.user.id, target_type="code_team", target_id=team_id,
            workspace_id=team.workspace_id, ip=client_ip(request), project=str(proj.id), into=into,
            strategy=body.strategy, commit=sha,
        )  # fmt: skip
    return await get_team(team_id, p)


@router.delete("/code/teams/{team_id}", status_code=204)
async def delete_team(
    team_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    """Delete a team that is not at work. Its sessions and branches stay (archive or delete them on their own)."""
    await _team_ctx(team_id, p, request, "coding.team.delete")
    async with db_session(p.user.id) as s:
        t = await s.get(CodeTeam, team_id, with_for_update=True)
        if t is None:
            return
        if t.status in LIVE and await _job_active(s, t.job_id):
            raise HTTPException(409, "The team is at work: cancel it first.")
        await s.delete(t)
