# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal worker: runs agent turns, email delivery and other durable jobs."""

from __future__ import annotations

import asyncio
import logging
import pathlib
import signal

from temporalio.worker import Worker

from virelo.config import get_settings
from virelo.temporal_client import get_client
from virelo.workflows.activities import ALL_ACTIVITIES
from virelo.workflows.definitions import ALL_WORKFLOWS

ALIVE = pathlib.Path("/tmp/virelo-worker-alive")
log = logging.getLogger("virelo.worker")


async def _heartbeat(worker: Worker) -> None:
    while True:
        if not worker.is_shutdown:
            ALIVE.touch()
        await asyncio.sleep(15)


async def run() -> None:
    s = get_settings()
    client = await get_client()
    worker = Worker(
        client,
        task_queue=s.temporal_task_queue,
        workflows=ALL_WORKFLOWS,
        activities=ALL_ACTIVITIES,
        max_concurrent_activities=64,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    hb = asyncio.create_task(_heartbeat(worker))
    log.info("worker started on task queue %s", s.temporal_task_queue)
    async with worker:
        await stop.wait()
    hb.cancel()


def main() -> None:
    logging.basicConfig(
        level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    asyncio.run(run())
