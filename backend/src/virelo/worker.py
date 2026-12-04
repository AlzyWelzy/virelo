# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal worker: runs agent turns, email delivery and other durable jobs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import pathlib
import signal

from temporalio.worker import Worker

from virelo.agents.activities import AGENT_ACTIVITIES
from virelo.automation.activities import ACTIVITIES as AUTOMATION_ACTIVITIES
from virelo.automation.workflow import WORKFLOWS as AUTOMATION_WORKFLOWS
from virelo.collab.activities import COLLAB_ACTIVITIES
from virelo.config import get_settings
from virelo.hub.workflows import HUB_ACTIVITIES, HUB_WORKFLOWS
from virelo.hub.workflows import ensure_schedule as ensure_hub_schedule
from virelo.jobs import handlers as _job_handlers  # noqa: F401  (registers job kinds)
from virelo.jobs.base import QUEUES
from virelo.jobs.runtime import JOB_ACTIVITIES, QUEUE_ACTIVITIES, JobWorkflow
from virelo.ops import metrics as ops_metrics
from virelo.ops.tracing import setup_tracing
from virelo.ops.workflows import OPS_ACTIVITIES, OPS_WORKFLOWS, ensure_schedule
from virelo.social.activities import SOCIAL_ACTIVITIES
from virelo.social.workflow import SOCIAL_WORKFLOWS
from virelo.social.workflow import ensure_schedules as ensure_social_schedules
from virelo.temporal_client import get_client
from virelo.workflows.activities import ALL_ACTIVITIES
from virelo.workflows.collab import COLLAB_WORKFLOWS, ensure_schedules
from virelo.workflows.definitions import ALL_WORKFLOWS
from virelo.workflows.webhooks import WEBHOOK_ACTIVITIES, WEBHOOK_WORKFLOWS

ALIVE = pathlib.Path("/tmp/virelo-worker-alive")
log = logging.getLogger("virelo.worker")


async def _heartbeat(workers: list[Worker]) -> None:
    while True:
        if not any(w.is_shutdown for w in workers):
            ALIVE.touch()
        await asyncio.sleep(15)


async def run() -> None:
    s = get_settings()
    setup_tracing("virelo-worker")
    ops_metrics.start_metrics_server()
    client = await get_client()
    try:
        await ensure_schedule(client)  # the every-minute ops monitor
    except Exception:
        log.exception("could not create or update the ops monitor schedule")
    workers = [
        Worker(
            client,
            task_queue=s.temporal_task_queue,
            workflows=[
                *ALL_WORKFLOWS,
                JobWorkflow,
                *WEBHOOK_WORKFLOWS,
                *COLLAB_WORKFLOWS,
                *AUTOMATION_WORKFLOWS,
                *OPS_WORKFLOWS,
                *SOCIAL_WORKFLOWS,
                *HUB_WORKFLOWS,
            ],
            activities=[
                *ALL_ACTIVITIES,
                *JOB_ACTIVITIES,
                *AGENT_ACTIVITIES,
                *WEBHOOK_ACTIVITIES,
                *COLLAB_ACTIVITIES,
                *AUTOMATION_ACTIVITIES,
                *OPS_ACTIVITIES,
                *SOCIAL_ACTIVITIES,
                *HUB_ACTIVITIES,
            ],
            max_concurrent_activities=64,
        )
    ]
    # One worker per resource queue. Its concurrency is the scheduling limit for that resource; a queue
    # can be left out (VIRELO_WORKER_QUEUES) so another host or a GPU-less install serves only some.
    wanted = [q.strip() for q in s.worker_queues.split(",") if q.strip()] if s.worker_queues else list(QUEUES)
    for name in wanted:
        if name not in QUEUES:
            log.warning("ignoring unknown queue %s", name)
            continue
        workers.append(
            Worker(
                client,
                task_queue=name,
                activities=QUEUE_ACTIVITIES,
                max_concurrent_activities=int(QUEUES[name]["concurrency"]),
            )
        )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await ensure_schedules(client, s.temporal_task_queue)
    await ensure_social_schedules(client, s.temporal_task_queue)
    await ensure_hub_schedule(client)  # Community Hub index refresh (never raises)
    hb = asyncio.create_task(_heartbeat(workers))
    log.info("worker started: %s + queues %s", s.temporal_task_queue, ", ".join(wanted))
    async with contextlib.AsyncExitStack() as stack:
        for w in workers:
            await stack.enter_async_context(w)
        await stop.wait()
    hb.cancel()


def main() -> None:
    logging.basicConfig(
        level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    asyncio.run(run())
