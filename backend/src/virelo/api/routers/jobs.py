# SPDX-License-Identifier: AGPL-3.0-or-later
"""Jobs API: every long-running operation has a persistent job id that can be polled, streamed or cancelled."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sse_starlette.sse import EventSourceResponse
from temporalio.client import WorkflowExecutionStatus

from virelo.api.deps import Principal, current_principal
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.db import db_session
from virelo.db.models import Job, RunStatus
from virelo.jobs.base import KINDS, QUEUES, kind_available
from virelo.jobs.service import ACTIVE, create_job, job_out
from virelo.temporal_client import get_client

router = APIRouter(tags=["jobs"])


class JobIn(BaseModel):
    kind: str = Field(max_length=100)
    input: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=3, ge=1, le=5)


@router.get("/jobs/kinds")
async def kinds(p: Principal = Depends(current_principal)) -> list[dict]:
    return [
        {
            "kind": k.name,
            "queue": k.queue,
            "about": k.about,
            "available": kind_available(k),
            "direct": k.direct,
            "input_schema": k.input_model.model_json_schema(),
        }
        for k in KINDS.values()
    ]


@router.post("/workspaces/{ws_id}/jobs", status_code=201)
async def submit(ws_id: uuid.UUID, body: JobIn, p: Principal = Depends(current_principal)) -> dict:
    kind = KINDS.get(body.kind)
    if kind is not None and not kind.direct:
        raise HTTPException(
            403, f"'{body.kind}' jobs are started from their own page, not through this endpoint."
        )
    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't start jobs.")
    # Priority 1-2 is reserved for administrators.
    prio = body.priority if p.user.is_superadmin else max(body.priority, 3)
    job = await create_job(p.user, ws_id, body.kind, body.input, prio)
    return job_out(job)


@router.get("/workspaces/{ws_id}/jobs")
async def list_jobs(
    ws_id: uuid.UUID,
    kind: str | None = Query(default=None, max_length=60),
    status: RunStatus | None = None,
    limit: int = Query(default=50, ge=1),  # at most 200 are returned
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        q = select(Job).where(Job.workspace_id == ws_id)
        if kind:
            q = q.where(Job.kind.startswith(kind))
        if status:
            q = q.where(Job.status == status)
        rows = (await s.scalars(q.order_by(Job.created_at.desc()).limit(min(limit, 200)))).all()
        return [job_out(j) for j in rows]


async def _get(s, job_id: uuid.UUID) -> Job:
    j = await s.get(Job, job_id)
    if not j:
        raise HTTPException(404, "Not found")
    return j


@router.get("/jobs/{job_id}")
async def get_job(job_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return job_out(await _get(s, job_id))


@router.post("/jobs/{job_id}/cancel")
async def cancel(job_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        j = await _get(s, job_id)
        if await my_role(s, j.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't cancel jobs.")
        if j.status not in ACTIVE:
            return job_out(j)
        wf = j.workflow_id
    handle = (await get_client()).get_workflow_handle(wf)
    try:
        await handle.cancel()
    except Exception as e:
        # A workflow that already ended can no longer record the cancellation; the job would stay active
        # (and count against the concurrent-jobs allowance) for ever. Close it here instead.
        try:
            ended = (await handle.describe()).status != WorkflowExecutionStatus.RUNNING
        except Exception:
            ended = False
        if not ended:
            raise HTTPException(503, f"Could not cancel: {type(e).__name__}") from e
        async with db_session(p.user.id) as s:
            j = await s.get(Job, job_id, with_for_update=True)
            if j is not None and j.status in ACTIVE:
                j.status, j.error, j.finished_at = RunStatus.cancelled, "Cancelled", func.now()
    return {"ok": True}


@router.get("/jobs/{job_id}/events")
async def events(job_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)):
    async with db_session(p.user.id) as s:
        await _get(s, job_id)

    async def gen():
        last = None
        while not await request.is_disconnected():
            async with db_session(p.user.id) as s:
                j = await s.get(Job, job_id)
            if j is None:
                return
            out = job_out(j)
            key = (out["status"], round(out["progress"], 3), json.dumps(out["output"], sort_keys=True)[:500])
            if key != last:
                last = key
                yield {"data": json.dumps(out)}
            if j.status not in ACTIVE:
                return
            await asyncio.sleep(1)

    return EventSourceResponse(gen(), ping=15)


@router.get("/jobs/queues/info")
async def queues(p: Principal = Depends(current_principal)) -> dict:
    return {"queues": QUEUES}
