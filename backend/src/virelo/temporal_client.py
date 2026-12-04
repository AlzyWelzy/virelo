# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio

from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.client import Client

from virelo.config import get_settings

_client: Client | None = None
_lock = asyncio.Lock()


async def get_client() -> Client:
    global _client
    async with _lock:
        if _client is None:
            from virelo.ops.metrics import temporal_runtime
            from virelo.ops.tracing import temporal_interceptors

            s = get_settings()
            _client = await Client.connect(
                s.temporal_address,
                namespace=s.temporal_namespace,
                plugins=[PydanticAIPlugin()],
                interceptors=temporal_interceptors(),  # tracing, when enabled
                **({"runtime": rt} if (rt := temporal_runtime()) else {}),  # SDK metrics (worker only)
            )
    return _client


async def start_email(outbox_id: str) -> None:
    from virelo.workflows.definitions import SendEmailWorkflow

    c = await get_client()
    await c.start_workflow(
        SendEmailWorkflow.run,
        outbox_id,
        id=f"email-{outbox_id}",
        task_queue=get_settings().temporal_task_queue,
    )
