# SPDX-License-Identifier: AGPL-3.0-or-later
"""Refreshing Hub index caches durably (Temporal): on request from the admin console and on a schedule."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

log = logging.getLogger("virelo.hub")
SCHEDULE_ID = "hub-refresh-sources"


@activity.defn(name="hub_list_sources")
async def list_sources() -> list[str]:
    from virelo.hub.sources import enabled_source_ids

    return await enabled_source_ids()


@activity.defn(name="hub_refresh_source")
async def refresh_source(source_id: str) -> dict[str, Any]:
    import uuid

    from virelo.hub.sources import refresh

    return await refresh(uuid.UUID(source_id))


@workflow.defn(name="HubRefreshSources")
class HubRefreshWorkflow:
    @workflow.run
    async def run(self, source_ids: list[str] | None = None) -> dict[str, Any]:
        ids = source_ids
        if not ids:
            ids = await workflow.execute_activity(list_sources, start_to_close_timeout=timedelta(seconds=30))
        out: dict[str, Any] = {}
        for sid in ids[:200]:
            try:
                out[sid] = await workflow.execute_activity(
                    refresh_source,
                    sid,
                    start_to_close_timeout=timedelta(minutes=2),
                    retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=5)),
                )
            except Exception as e:  # one broken index must not stop the others
                out[sid] = {"status": "error", "error": type(e).__name__}
        return out


HUB_WORKFLOWS = [HubRefreshWorkflow]
HUB_ACTIVITIES = [list_sources, refresh_source]


async def start_refresh(source_ids: list[str] | None = None) -> None:
    import uuid

    from virelo.config import get_settings
    from virelo.temporal_client import get_client

    client = await get_client()
    await client.start_workflow(
        HubRefreshWorkflow.run,
        source_ids,
        id=f"hub-refresh-{uuid.uuid4()}",
        task_queue=get_settings().temporal_task_queue,
        execution_timeout=timedelta(minutes=30),
    )


async def ensure_schedule(client: Any) -> None:
    """Re-fetch enabled indexes every VIRELO_HUB_REFRESH_HOURS (paused when 0). Also adds the default
    index once if one is configured. Never stops the worker from starting."""
    from temporalio.client import (
        Schedule,
        ScheduleActionStartWorkflow,
        ScheduleAlreadyRunningError,
        ScheduleIntervalSpec,
        ScheduleOverlapPolicy,
        SchedulePolicy,
        ScheduleSpec,
        ScheduleState,
        ScheduleUpdate,
    )

    from virelo.config import get_settings
    from virelo.hub.sources import ensure_default_source

    try:
        await ensure_default_source()
    except Exception:
        log.warning("could not add the default Hub index", exc_info=True)
    hours = get_settings().hub_refresh_hours
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            HubRefreshWorkflow.run,
            None,
            id="hub-refresh-scheduled",
            task_queue=get_settings().temporal_task_queue,
            execution_timeout=timedelta(minutes=30),
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(hours=max(1, hours)))]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        state=ScheduleState(paused=hours <= 0, note="" if hours > 0 else "VIRELO_HUB_REFRESH_HOURS=0"),
    )
    try:
        try:
            await client.create_schedule(SCHEDULE_ID, schedule)
        except ScheduleAlreadyRunningError:
            await client.get_schedule_handle(SCHEDULE_ID).update(lambda _i: ScheduleUpdate(schedule=schedule))
    except Exception:
        log.warning("could not create or update the Hub refresh schedule", exc_info=True)
