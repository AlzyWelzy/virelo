# SPDX-License-Identifier: AGPL-3.0-or-later
"""The job workflow and its activities.

JobWorkflow (default queue) marks the job running, runs `execute_job` on the kind's resource queue, and
records the outcome. A crashed worker's activity is retried after its heartbeat times out; a cancelled
job cancels the activity.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, CancelledError

with workflow.unsafe.imports_passed_through():
    from sqlalchemy import func, update

    from virelo.db import db_session
    from virelo.db.models import Job, RunStatus
    from virelo.jobs.base import _ENDING_JOB, _ENDING_WORKSPACE, KINDS, JobContext, JobFailed
    from virelo.services.events import emit_event


@dataclass
class JobSpec:
    kind: str
    queue: str
    timeout_s: int
    max_attempts: int
    priority: int


@dataclass
class JobEnd:
    job_id: str
    status: str
    output: dict[str, Any] = field(default_factory=dict)
    error: str = ""


@activity.defn
async def job_begin(job_id: str) -> JobSpec:
    async with db_session(is_admin=True) as s:
        job = await s.get(Job, uuid.UUID(job_id))
        if job is None:
            raise ApplicationError("job not found", non_retryable=True)
        kind = KINDS.get(job.kind)
        if kind is None:
            raise ApplicationError(f"unknown job kind {job.kind}", non_retryable=True)
        if job.status == RunStatus.queued:
            job.status = RunStatus.running
            job.started_at = func.now()
        return JobSpec(job.kind, kind.queue, kind.timeout_s, kind.max_attempts, job.priority)


HEARTBEAT_EVERY_S = 30.0


async def _keep_alive(every: float) -> None:
    """Heartbeat while the handler runs (a dead worker stops heartbeating, so it is still noticed)."""
    while True:
        await asyncio.sleep(every)
        activity.heartbeat({"alive": True})


@activity.defn
async def execute_job(job_id: str) -> dict[str, Any]:
    jid = uuid.UUID(job_id)
    async with db_session(is_admin=True) as s:
        job = await s.get(Job, jid)
        if job is None:
            raise ApplicationError("job not found", non_retryable=True)
        kind = KINDS[job.kind]
        ctx = JobContext(
            job_id=jid, workspace_id=job.workspace_id, user_id=job.created_by, kind=job.kind, input=job.input
        )
    try:
        inp = kind.input_model.model_validate(ctx.input)
    except Exception as e:
        raise ApplicationError(f"invalid input: {e}", non_retryable=True) from e

    last = {"t": 0.0}

    async def on_progress(fraction: float, note: str) -> None:
        now = time.monotonic()
        if now - last["t"] < 1.0 and fraction < 1.0:
            return
        last["t"] = now
        async with db_session(is_admin=True) as s:
            await s.execute(
                update(Job)
                .where(Job.id == jid)
                .values(progress=fraction, output=Job.output.op("||")({"note": note}))
            )

    ctx.progress_cb = on_progress
    # Handlers heartbeat between steps, but one step (a long speech generation, waiting for the speech
    # service's lock, a slow ComfyUI run) can outlast the heartbeat timeout. Without this, Temporal would
    # presume the worker dead and start a second attempt while the first is still producing its output
    # (duplicate assets and usage), and a cancel would never reach the activity.
    beat = asyncio.create_task(_keep_alive(HEARTBEAT_EVERY_S))
    try:
        out = await kind.handler(ctx, inp)
    except JobFailed as e:
        raise ApplicationError(str(e), non_retryable=True) from e
    finally:
        beat.cancel()
    out = dict(out or {})
    out.setdefault("seconds", round(ctx.elapsed, 3))
    return out


@activity.defn
async def job_end(end: JobEnd) -> None:
    async with db_session(is_admin=True) as s:
        job = await s.get(Job, uuid.UUID(end.job_id))
        if job is None:
            return
        transitioned = job.status in (RunStatus.queued, RunStatus.running)
        job.status = RunStatus(end.status)
        if end.output:
            job.output = {k: v for k, v in end.output.items() if k != "note"}
        job.error = end.error[:4000]
        job.progress = 1.0 if end.status == "succeeded" else job.progress
        job.finished_at = func.now()
        kind_name, raw_input = job.kind, dict(job.input or {})
        ws_id, event = (
            job.workspace_id,
            {
                "job_id": end.job_id,
                "kind": job.kind,
                "status": end.status,
                "error": job.error,
                "output": dict(job.output or {}),
                "created_by": str(job.created_by) if job.created_by else None,
            },
        )
    if transitioned:  # an activity retry after the outcome was saved must not emit a second event
        await emit_event(ws_id, f"job.{end.status}", event)
    from virelo.collab.notifications import job_finished

    if transitioned:
        await job_finished(uuid.UUID(end.job_id))  # opt-in notification; never raises
    kind = KINDS.get(kind_name)
    if end.status != "succeeded" and kind and kind.on_unsuccessful:
        token = _ENDING_WORKSPACE.set(ws_id)  # hooks check their row is in this workspace
        job_token = _ENDING_JOB.set(uuid.UUID(end.job_id))
        try:
            await kind.on_unsuccessful(kind.input_model.model_validate(raw_input), end.status, end.error)
        except Exception:  # cleanup must never make recording the outcome fail
            activity.logger.exception("on_unsuccessful hook failed for job %s", end.job_id)
        finally:
            _ENDING_JOB.reset(job_token)
            _ENDING_WORKSPACE.reset(token)


DB = dict(start_to_close_timeout=timedelta(seconds=60), retry_policy=RetryPolicy(maximum_attempts=10))


def _cause(e: BaseException) -> str:
    while isinstance(e, ActivityError) and e.cause is not None:
        e = e.cause
    return getattr(e, "message", None) or str(e) or type(e).__name__


@workflow.defn(name="Job")
class JobWorkflow:
    @workflow.run
    async def run(self, job_id: str) -> str:
        try:
            # Inside the try: a job cancelled before it started (or whose start failed) must still be
            # recorded as cancelled/failed, or its row would stay "queued" forever and keep counting
            # against the user's concurrent-job limit.
            spec: JobSpec = await workflow.execute_activity(job_begin, job_id, **DB)
            out = await workflow.execute_activity(
                execute_job,
                job_id,
                task_queue=spec.queue,
                start_to_close_timeout=timedelta(seconds=spec.timeout_s),
                # execute_job heartbeats every 30 s while the handler runs; a dead worker is noticed quickly.
                heartbeat_timeout=timedelta(minutes=3),
                retry_policy=RetryPolicy(
                    maximum_attempts=spec.max_attempts,
                    initial_interval=timedelta(seconds=5),
                    backoff_coefficient=3.0,
                    non_retryable_error_types=["ValidationError"],
                ),
            )
        except (asyncio.CancelledError, CancelledError, ActivityError) as e:
            cancelled = isinstance(e, asyncio.CancelledError | CancelledError) or isinstance(
                getattr(e, "cause", None), CancelledError
            )
            # Record the outcome even when the workflow itself is being cancelled.
            await asyncio.shield(
                workflow.execute_activity(
                    job_end,
                    JobEnd(
                        job_id, "cancelled" if cancelled else "failed", error="" if cancelled else _cause(e)
                    ),
                    **DB,
                )
            )
            if cancelled:
                raise
            return job_id
        await workflow.execute_activity(job_end, JobEnd(job_id, "succeeded", out), **DB)
        return job_id


JOB_ACTIVITIES = [job_begin, job_end]
QUEUE_ACTIVITIES = [execute_job]
