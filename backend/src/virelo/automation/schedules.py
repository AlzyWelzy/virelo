# SPDX-License-Identifier: AGPL-3.0-or-later
"""Schedule triggers as Temporal Schedules.

Each automation has at most one schedule (`automation-<id>`), present only while the automation is enabled and
its current version has a schedule trigger. A firing starts AutomationRun without a run row; the first
activity creates the row, after checking the automation is still enabled and still has that trigger, so a
stale schedule can never run anything. Overlapping firings are skipped and missed firings are not caught up
after downtime (beyond a few minutes).
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from virelo.automation import cron, graph
from virelo.automation.limits import limits
from virelo.config import get_settings


def schedule_id(automation_id: uuid.UUID | str) -> str:
    return f"automation-{automation_id}"


async def sync_schedule(automation_id: uuid.UUID, enabled: bool, g: graph.Graph | None) -> None:
    """Create, update or delete the automation's schedule. Raises if Temporal cannot be reached."""
    from temporalio.client import (
        Schedule,
        ScheduleActionStartWorkflow,
        ScheduleAlreadyRunningError,
        ScheduleOverlapPolicy,
        SchedulePolicy,
        ScheduleSpec,
        ScheduleState,
        ScheduleUpdate,
    )
    from temporalio.service import RPCError, RPCStatusCode

    from virelo.automation.activities import RunInput
    from virelo.automation.workflow import AutomationRunWorkflow
    from virelo.temporal_client import get_client

    client = await get_client()
    sid = schedule_id(automation_id)
    handle = client.get_schedule_handle(sid)
    nodes = graph.schedule_nodes(g) if (enabled and g is not None) else []
    if not nodes:
        try:
            await handle.delete()
        except RPCError as e:
            if e.status != RPCStatusCode.NOT_FOUND:
                raise
        return
    node, cfg = nodes[0]
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            AutomationRunWorkflow.run,
            RunInput(automation_id=str(automation_id), trigger="schedule", trigger_node_id=node.id),
            id=f"automation-sched-{automation_id}",
            task_queue=get_settings().temporal_task_queue,
            execution_timeout=timedelta(seconds=limits().max_run_seconds + 3600),
        ),
        spec=ScheduleSpec(cron_expressions=[cron.normalise(cfg.cron)], time_zone_name=cfg.timezone),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP, catchup_window=timedelta(minutes=5)),
        state=ScheduleState(note=f"Virelo automation {automation_id}"),
    )
    try:
        await client.create_schedule(sid, schedule)
    except ScheduleAlreadyRunningError:
        await handle.update(lambda _old: ScheduleUpdate(schedule=schedule))


async def next_runs(automation_id: uuid.UUID, n: int = 3) -> list[str]:
    """Upcoming firing times (ISO 8601), or [] if there is no schedule."""
    from temporalio.service import RPCError

    from virelo.temporal_client import get_client

    try:
        desc = await (await get_client()).get_schedule_handle(schedule_id(automation_id)).describe()
    except RPCError:
        return []
    return [t.isoformat() for t in desc.info.next_action_times[:n]]
