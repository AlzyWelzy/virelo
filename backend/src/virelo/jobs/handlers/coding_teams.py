# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `coding.team` job: plans a coding team (when it has no tasks yet) and runs it (docs/CODING_TEAMS.md).

The job calls services/coding_team_engine.step() every few seconds until the team stops running. Each step works
from the database, so a retried attempt (after a worker restart) carries on where the last one stopped.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid

from pydantic import BaseModel
from sqlalchemy import func, select

from virelo.db import db_session
from virelo.db.models_coding import CodeProject, CodeTeam, CodeTeamTask
from virelo.jobs.base import JobContext, JobFailed, ending_job_id, job_kind, owned_by_ending_job
from virelo.services import coding as ops
from virelo.services import coding_team_engine as engine
from virelo.services import coding_teams as teams
from virelo.services.sandbox import SandboxClient, SandboxError, target_for

STEP_EVERY_S = 8
MAX_HOURS = 24


class TeamIn(BaseModel):
    team_id: uuid.UUID
    start: bool = True  # after planning, start running at once


async def _plan(ctx: JobContext, team: CodeTeam, start: bool) -> None:
    from virelo.agents.team_agents import make_plan

    async with db_session(ctx.user_id) as s:
        proj = await s.get(CodeProject, team.project_id)
    await ctx.progress(0.05, "Reading the project")
    try:
        tree = await ops.tree(SandboxClient(), target_for(proj), "", 8, limit=3000)
        files = [e["path"] for e in tree.get("entries", []) if e["type"] == "file"]
    except SandboxError:
        files = []
    await ctx.progress(0.1, "Planning the tasks")
    try:
        from virelo.services.coding_team_engine import _agent_model

        plan = await make_plan(team.goal, files, model=await _agent_model(ctx.user_id, team, "planner"))
    except Exception as e:
        async with db_session(ctx.user_id) as s:
            t = await s.get(CodeTeam, team.id)
            t.status, t.error, t.updated_at = "failed", f"Planning failed: {e}"[:2000], func.now()
        raise JobFailed(f"Planning failed: {e}") from e
    warnings = teams.check_plan(plan.tasks, files)
    async with db_session(ctx.user_id) as s:
        t = await s.get(CodeTeam, team.id)
        if t is None or t.status != "planning":
            return
        for i, task in enumerate(plan.tasks):
            s.add(
                CodeTeamTask(
                    workspace_id=t.workspace_id,
                    team_id=t.id,
                    position=i,
                    **task.model_dump(),
                )
            )
        t.warnings, t.note = warnings, plan.note
        t.status = "running" if start else "planned"
        t.updated_at = func.now()


async def _on_end(inp: TeamIn, status: str, error: str) -> None:
    async with db_session(is_admin=True) as s:
        t = await s.get(CodeTeam, inp.team_id)
        if (
            t is not None
            and owned_by_ending_job(t.workspace_id)
            and t.job_id == ending_job_id()
            and t.status in ("planning", "running")
        ):
            t.status = "cancelled" if status == "cancelled" else "failed"
            t.error = t.error or (
                "Cancelled." if status == "cancelled" else f"The team's job ended: {error}"[:2000]
            )
            t.finished_at = t.updated_at = func.now()


@job_kind(
    "coding.team",
    queue="cpu-default",
    input_model=TeamIn,
    timeout_s=MAX_HOURS * 3600,
    max_attempts=5,
    about="Plan and run a coding team: several agents on one goal, reviewed and merged",
    on_unsuccessful=_on_end,
    direct=False,
)
async def run_team(ctx: JobContext, inp: TeamIn) -> dict:
    assert ctx.user_id is not None
    for _ in range(60):  # the API records this job's id on the team just after starting it
        async with db_session(ctx.user_id) as s:
            team = await s.get(CodeTeam, inp.team_id)
            if team is None or team.workspace_id != ctx.workspace_id:
                raise JobFailed("The team is gone.")
            s.expunge(team)
        if team.job_id is not None:
            break
        await asyncio.sleep(1)
    if team.job_id != ctx.job_id:
        return {"status": team.status, "superseded": True}
    if team.status == "planning":
        await _plan(ctx, team, inp.start)
    steps, last = 0, ""
    while True:
        # One job runs a team at a time: a newer job (the team was started again) takes over from this one.
        async with db_session(ctx.user_id) as s:
            team = await s.get(CodeTeam, inp.team_id)
            if team is None or team.job_id != ctx.job_id or team.status != "running":
                return {"status": team.status if team else "gone", "steps": steps}
        await _with_heartbeat(ctx, engine.step(inp.team_id, ctx.user_id))
        steps += 1
        async with db_session(ctx.user_id) as s:
            team = await s.get(CodeTeam, inp.team_id)
            counts: dict[str, int] = {}
            if team is not None:
                rows = (
                    await s.execute(
                        select(CodeTeamTask.status, func.count())
                        .where(CodeTeamTask.team_id == team.id)
                        .group_by(CodeTeamTask.status)
                    )
                ).all()
                counts = {k: int(v) for k, v in rows}
        note = f"{team.status if team else 'gone'}: " + ", ".join(
            f"{v} {k}" for k, v in sorted(counts.items())
        )
        if note != last:  # progress writes to the database: only when something changed
            total = sum(counts.values()) or 1
            await ctx.progress(0.1 + 0.85 * counts.get("merged", 0) / total, note)
            last = note
        # Read again (not the step's answer): the team may have been started again in the meantime.
        if team is None or team.status != "running":
            return {"status": team.status if team else "gone", "tasks": counts, "steps": steps}
        await asyncio.sleep(STEP_EVERY_S)


async def _with_heartbeat(ctx: JobContext, coro):
    """Await `coro` while heartbeating: a step may wait minutes (a review, the QA command)."""
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=20)
            if done:
                return task.result()
            with contextlib.suppress(Exception):
                ctx.heartbeat("working")
    finally:
        if not task.done():  # the job was cancelled
            task.cancel()
