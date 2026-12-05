# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creating jobs: validation, resource admission (local quotas) and starting the durable workflow."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, text

from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Job, RunStatus
from virelo.jobs.base import KINDS, kind_available

ACTIVE = (RunStatus.queued, RunStatus.running)
# Built-in defaults. An administrator can override them for the whole installation (admin console → Quotas,
# stored in system_settings) and per user (users.quotas); see services/quotas.py.
DEFAULT_QUOTAS: dict[str, float] = {
    "max_concurrent_jobs": 4,
    "images_per_day": 200,
    "video_seconds_per_day": 120,
    "speech_seconds_per_day": 3600,
    "documents_per_day": 500,
    "renders_per_day": 50,
}


def job_out(j: Job) -> dict[str, Any]:
    return {
        "id": str(j.id),
        "workspace_id": str(j.workspace_id),
        "kind": j.kind,
        "status": j.status.value,
        "priority": j.priority,
        "queue": j.queue,
        "input": j.input,
        "output": j.output,
        "progress": j.progress,
        "error": j.error,
        "created_by": str(j.created_by) if j.created_by else None,
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "started_at": j.started_at.isoformat() if j.started_at else None,
        "finished_at": j.finished_at.isoformat() if j.finished_at else None,
    }


async def admit(s, user, kind_name: str, inp: Any) -> None:
    from virelo.ops.admission import check_admission

    await check_admission(s)  # paused while the data disk is nearly full (D-11) or by an administrator
    from virelo.services.quotas import effective_quotas

    kind = KINDS[kind_name]
    # Count-then-insert is only safe one request at a time per user: without this, a handful of parallel
    # requests all see the same counts and together pass max_concurrent_jobs and the daily allowances.
    # Held until the caller's transaction (which inserts the job) commits.
    await s.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"virelo-admit:{user.id}"})
    q = await effective_quotas(s, user)
    active = await s.scalar(
        select(func.count()).select_from(Job).where(Job.created_by == user.id, Job.status.in_(ACTIVE))
    )
    if active >= q["max_concurrent_jobs"]:
        raise HTTPException(429, f"You already have {active} jobs running or queued. Wait for one to finish.")
    if kind.quota and kind.quota in q:
        since = datetime.now(UTC) - timedelta(days=1)
        rows = (
            await s.scalars(
                select(Job).where(
                    Job.created_by == user.id, Job.created_at > since, Job.status != RunStatus.failed
                )
            )
        ).all()
        used = sum(
            KINDS[j.kind].cost(KINDS[j.kind].input_model.model_validate(j.input))
            for j in rows
            if j.kind in KINDS and KINDS[j.kind].quota == kind.quota
        )
        if used + kind.cost(inp) > float(q[kind.quota]):
            raise HTTPException(
                429, f"Daily allowance '{kind.quota}' ({q[kind.quota]:g}) on this installation is used up."
            )


async def create_job(
    user, workspace_id: uuid.UUID, kind_name: str, payload: dict[str, Any], priority: int = 3
) -> Job:
    """Validate, admit and insert a job (own transaction, committed), then start its workflow."""
    from virelo.jobs.runtime import JobWorkflow
    from virelo.temporal_client import get_client

    kind = KINDS.get(kind_name)
    if kind is None:
        raise HTTPException(400, f"Unknown job kind '{kind_name}'")
    if not kind_available(kind):
        raise HTTPException(409, f"'{kind_name}' needs a GPU, and this installation runs in CPU mode.")
    try:
        inp = kind.input_model.model_validate(payload)
    except Exception as e:
        raise HTTPException(422, f"Invalid input for {kind_name}: {e}") from e

    async def insert(sess) -> Job:
        await admit(sess, user, kind_name, inp)
        job = Job(
            workspace_id=workspace_id,
            created_by=user.id,
            kind=kind_name,
            status=RunStatus.queued,
            priority=max(1, min(5, priority)),
            queue=kind.queue,
            input=inp.model_dump(mode="json"),
            output={},
            progress=0.0,
            error="",
            usage={},
        )
        sess.add(job)
        await sess.flush()
        job.workflow_id = f"job-{job.id}"
        await sess.flush()
        await sess.refresh(job)
        return job

    async with db_session(user.id) as sess:
        job = await insert(sess)
    try:
        client = await get_client()  # inside the try: an unreachable Temporal must not leave a queued orphan
        await client.start_workflow(
            JobWorkflow.run, str(job.id), id=job.workflow_id, task_queue=get_settings().temporal_task_queue
        )
    except Exception as e:
        async with db_session(is_admin=True) as sess:
            j = await sess.get(Job, job.id)
            j.status, j.error, j.finished_at = RunStatus.failed, f"Could not start: {e}", func.now()
        raise HTTPException(503, "The job system is unavailable right now; try again shortly.") from e
    return job


async def queue_has_workers(queue: str) -> bool | None:
    """Whether any worker polls a resource queue right now: True/False, or None if Temporal can't tell.

    A job on a queue no worker serves (VIRELO_WORKER_QUEUES leaves it out, or that worker is down) waits
    forever, so callers that must not leave a "queued" state behind check this first. Temporal remembers
    pollers for a few minutes, so a worker restart does not make a queue look unserved.
    """
    from temporalio.api.enums.v1 import TaskQueueKind, TaskQueueType
    from temporalio.api.taskqueue.v1 import TaskQueue
    from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest

    from virelo.temporal_client import get_client

    try:
        client = await get_client()
        resp = await client.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(
                namespace=client.namespace,
                task_queue=TaskQueue(name=queue, kind=TaskQueueKind.TASK_QUEUE_KIND_NORMAL),
                task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY,
            )
        )
    except Exception:
        return None
    return len(resp.pollers) > 0
