# SPDX-License-Identifier: AGPL-3.0-or-later
"""The job workflow records an outcome however it ends, also before its job was started (Temporal dev server)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.worker import Replayer, Worker

from virelo.jobs.runtime import JobEnd, JobSpec, JobWorkflow


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def temporal():
    from temporalio.testing import WorkflowEnvironment

    try:
        env = await asyncio.wait_for(WorkflowEnvironment.start_local(namespace="default"), 120)
    except Exception as e:  # no network to download the dev server, unsupported platform, ...
        pytest.skip(f"Temporal dev server unavailable: {e}")
    client = await Client.connect(env.client.service_client.config.target_host, namespace="default")
    try:
        yield client
    finally:
        await env.shutdown()


class Fakes:
    def __init__(self, begin_mode: str):
        self.begin_mode = begin_mode
        self.begun = asyncio.Event()
        self.ended: list[JobEnd] = []

    def activities(self, queue: str):
        @activity.defn(name="job_begin")
        async def job_begin(job_id: str) -> JobSpec:
            self.begun.set()
            if self.begin_mode == "hang":  # the default queue is backlogged: never gets going
                while True:
                    await asyncio.sleep(0.2)
                    activity.heartbeat()
            if self.begin_mode == "fail":
                raise ApplicationError("unknown job kind gone.kind", non_retryable=True)
            return JobSpec("t", queue, 60, 1, 3)

        @activity.defn(name="execute_job")
        async def execute_job(job_id: str) -> dict:
            return {"ok": True}

        @activity.defn(name="job_end")
        async def job_end(end: JobEnd) -> None:
            self.ended.append(end)

        return [job_begin, execute_job, job_end]


async def _run(client: Client, fakes: Fakes, cancel: bool):
    queue = f"q-{uuid.uuid4().hex[:8]}"
    async with Worker(client, task_queue=queue, workflows=[JobWorkflow], activities=fakes.activities(queue)):
        handle = await client.start_workflow(
            JobWorkflow.run,
            str(uuid.uuid4()),
            id=f"job-{uuid.uuid4()}",
            task_queue=queue,
            execution_timeout=timedelta(minutes=1),
        )
        if cancel:
            await asyncio.wait_for(fakes.begun.wait(), 30)
            await handle.cancel()
        with pytest.raises(WorkflowFailureError) if cancel else _nothing():
            await asyncio.wait_for(handle.result(), 45)
    await Replayer(workflows=[JobWorkflow]).replay_workflow(await handle.fetch_history())


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


async def test_cancelled_before_it_started_is_recorded(temporal):
    fakes = Fakes("hang")
    await _run(temporal, fakes, cancel=True)
    assert [e.status for e in fakes.ended] == ["cancelled"]


async def test_a_failing_start_is_recorded_as_failed(temporal):
    fakes = Fakes("fail")
    await _run(temporal, fakes, cancel=False)
    assert [e.status for e in fakes.ended] == ["failed"] and "unknown job kind" in fakes.ended[0].error


async def test_normal_job_still_succeeds(temporal):
    fakes = Fakes("ok")
    await _run(temporal, fakes, cancel=False)
    assert [e.status for e in fakes.ended] == ["succeeded"]
