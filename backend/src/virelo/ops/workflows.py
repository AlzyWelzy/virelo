# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal side of operations.

* `OpsMonitor`: started every minute by the Temporal schedule `virelo-ops-monitor` (overlaps skipped):
  collect checks -> reconcile incidents/status/admission -> restarts through the recovery service ->
  alerts -> start an analysis for new critical incidents.
* `OpsAnalysis`: the ops agent's write-up for one incident.
* `OpsManualRestart`: an administrator's restart request from the admin console (the API never talks to
  the recovery service itself).
All I/O happens in activities; workflow code is deterministic.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from virelo.ops.settings import ops_settings

SCHEDULE_ID = "virelo-ops-monitor"


@dataclass
class CollectOut:
    observations: list[dict[str, Any]]
    disk_pct: float | None
    job_durations: list[list[Any]] = field(default_factory=list)


@dataclass
class RestartIn:
    service: str
    reason: str
    incident_id: str = ""
    actor: str = ""  # administrator user id for manual restarts
    allow_protected: bool = False


@dataclass
class ReconcileOut:
    restarts: list[RestartIn]
    analyze: list[str]


@activity.defn
async def ops_collect() -> CollectOut:
    from virelo.ops.checks import collect

    c = await collect()
    return CollectOut([o.to_dict() for o in c.observations], c.disk_pct, [list(d) for d in c.job_durations])


@activity.defn
async def ops_reconcile(inp: CollectOut) -> ReconcileOut:
    from virelo.ops import metrics
    from virelo.ops.checks import Observation
    from virelo.ops.incidents import apply_cycle

    obs = [Observation.from_dict(o) for o in inp.observations]
    res = await apply_cycle(obs, inp.disk_pct, ops_settings())
    metrics.publish(obs, res.open_by_severity, inp.disk_pct, bool(res.admission.get("paused")), time.time())
    metrics.observe_jobs(inp.job_durations, time.time())
    return ReconcileOut([RestartIn(r.service, r.reason, r.incident_id) for r in res.restarts], res.analyze)


@activity.defn
async def ops_restart(req: RestartIn) -> dict[str, Any]:
    import uuid

    from virelo.ops.remediation import restart_service

    return await restart_service(
        req.service,
        reason=req.reason,
        incident_id=req.incident_id,
        actor=uuid.UUID(req.actor) if req.actor else None,
        allow_protected=req.allow_protected,
    )


@activity.defn
async def ops_notify(analyze: list[str]) -> int:
    from virelo.ops.alerts import send_due_alerts

    s = ops_settings()
    n = await send_due_alerts(s)
    if analyze and s.ops_agent_enabled:
        from virelo.temporal_client import get_client

        client = await get_client()
        for incident_id in analyze:
            await start_analysis(client, incident_id)
    return n


async def start_analysis(client: Any, incident_id: str, suffix: str = "auto") -> str:
    from temporalio.common import WorkflowIDConflictPolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError

    from virelo.config import get_settings

    wid = f"ops-analysis-{incident_id}-{suffix}"
    try:
        await client.start_workflow(
            OpsAnalysisWorkflow.run,
            incident_id,
            id=wid,
            task_queue=get_settings().temporal_task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
    except WorkflowAlreadyStartedError:
        pass
    return wid


@activity.defn
async def ops_analyze(incident_id: str) -> str:
    from virelo.ops.agent import analyze_incident

    a = await analyze_incident(incident_id)
    return "error" if a.get("error") else "ok"


SHORT = dict(start_to_close_timeout=timedelta(seconds=55), retry_policy=RetryPolicy(maximum_attempts=2))


@workflow.defn(name="OpsMonitor")
class OpsMonitorWorkflow:
    @workflow.run
    async def run(self) -> str:
        collected: CollectOut = await workflow.execute_activity(
            ops_collect,
            start_to_close_timeout=timedelta(seconds=50),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
        plan: ReconcileOut = await workflow.execute_activity(ops_reconcile, collected, **SHORT)
        restarted = 0
        for r in plan.restarts:
            await workflow.execute_activity(
                ops_restart,
                r,
                start_to_close_timeout=timedelta(minutes=3),
                # Never retried: a lost answer must not turn into a second restart.
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
            restarted += 1
        sent = await workflow.execute_activity(ops_notify, plan.analyze, **SHORT)
        return f"{len(collected.observations)} checks, {restarted} restarts, {sent} alerts"


@workflow.defn(name="OpsAnalysis")
class OpsAnalysisWorkflow:
    @workflow.run
    async def run(self, incident_id: str) -> str:
        return await workflow.execute_activity(
            ops_analyze,
            incident_id,
            # The model server can be loading; retry for a while, then give up (the result says why).
            start_to_close_timeout=timedelta(minutes=10),
            retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=30)),
        )


@workflow.defn(name="OpsManualRestart")
class OpsManualRestartWorkflow:
    @workflow.run
    async def run(self, req: RestartIn) -> dict[str, Any]:
        return await workflow.execute_activity(
            ops_restart,
            req,
            start_to_close_timeout=timedelta(minutes=3),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


OPS_WORKFLOWS = [OpsMonitorWorkflow, OpsAnalysisWorkflow, OpsManualRestartWorkflow]
OPS_ACTIVITIES = [ops_collect, ops_reconcile, ops_restart, ops_notify, ops_analyze]


async def ensure_schedule(client: Any) -> None:
    """Create or update the every-minute schedule (paused when VIRELO_OPS_ENABLED=false)."""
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

    s = ops_settings()
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            OpsMonitorWorkflow.run,
            id="ops-monitor",
            task_queue=get_settings().temporal_task_queue,
            execution_timeout=timedelta(minutes=5),
        ),
        spec=ScheduleSpec(
            intervals=[ScheduleIntervalSpec(every=timedelta(seconds=max(30, s.ops_interval_s)))]
        ),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP, catchup_window=timedelta(minutes=2)),
        state=ScheduleState(
            paused=not s.ops_enabled, note="" if s.ops_enabled else "VIRELO_OPS_ENABLED=false"
        ),
    )
    try:
        await client.create_schedule(SCHEDULE_ID, schedule)
    except ScheduleAlreadyRunningError:
        handle = client.get_schedule_handle(SCHEDULE_ID)
        await handle.update(lambda _inp: ScheduleUpdate(schedule=schedule))
