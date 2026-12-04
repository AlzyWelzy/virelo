# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workflows for exports, notification digests, retention and account purges, and their schedules."""

from __future__ import annotations

import logging
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from virelo.collab.activities import (
        ExportFailure,
        PurgeInput,
        apply_retention,
        expire_exports,
        fail_export,
        purge_account,
        purge_due_accounts,
        run_personal_export,
        send_notification_digests,
    )

log = logging.getLogger("virelo.workflows.collab")

DB = dict(
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy=RetryPolicy(maximum_attempts=10, initial_interval=timedelta(seconds=2)),
)
MAINTENANCE = dict(
    start_to_close_timeout=timedelta(hours=1),
    heartbeat_timeout=timedelta(minutes=10),
    retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=30)),
)


def _cause(e: BaseException) -> str:
    while isinstance(e, ActivityError) and e.cause is not None:
        e = e.cause
    return getattr(e, "message", None) or str(e) or type(e).__name__


@workflow.defn(name="PersonalExport")
class PersonalExportWorkflow:
    @workflow.run
    async def run(self, export_id: str) -> str:
        try:
            return await workflow.execute_activity(
                run_personal_export,
                export_id,
                start_to_close_timeout=timedelta(hours=6),
                heartbeat_timeout=timedelta(minutes=3),
                retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=10)),
            )
        except ActivityError as e:
            await workflow.execute_activity(fail_export, ExportFailure(export_id, _cause(e)), **DB)
            return "failed"


@workflow.defn(name="NotificationDigest")
class NotificationDigestWorkflow:
    @workflow.run
    async def run(self) -> dict:
        return await workflow.execute_activity(send_notification_digests, **MAINTENANCE)


@workflow.defn(name="CollabDaily")
class CollabDailyWorkflow:
    """Retention (delete old conversations) and export expiry."""

    @workflow.run
    async def run(self) -> dict:
        kept = await workflow.execute_activity(apply_retention, **MAINTENANCE)
        expired = await workflow.execute_activity(expire_exports, **MAINTENANCE)
        return {"retention": kept, "exports": expired}


@workflow.defn(name="AccountPurgeSweep")
class AccountPurgeSweepWorkflow:
    """Purges accounts whose 7-day grace period has ended."""

    @workflow.run
    async def run(self) -> dict:
        return await workflow.execute_activity(purge_due_accounts, **MAINTENANCE)


@workflow.defn(name="AccountPurge")
class AccountPurgeWorkflow:
    """Immediate purge requested by an administrator."""

    @workflow.run
    async def run(self, inp: PurgeInput) -> dict:
        return await workflow.execute_activity(purge_account, inp, **MAINTENANCE)


COLLAB_WORKFLOWS = [
    PersonalExportWorkflow,
    NotificationDigestWorkflow,
    CollabDailyWorkflow,
    AccountPurgeSweepWorkflow,
    AccountPurgeWorkflow,
]


def schedules(task_queue: str) -> dict:
    """Schedule id -> Schedule. Times are UTC."""
    from temporalio.client import (
        Schedule,
        ScheduleActionStartWorkflow,
        ScheduleCalendarSpec,
        ScheduleIntervalSpec,
        ScheduleOverlapPolicy,
        SchedulePolicy,
        ScheduleRange,
        ScheduleSpec,
    )

    def make(wf, sid: str, spec: ScheduleSpec) -> Schedule:
        return Schedule(
            action=ScheduleActionStartWorkflow(wf.run, id=sid, task_queue=task_queue),
            spec=spec,
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        )

    return {
        "virelo-notification-digest": make(
            NotificationDigestWorkflow,
            "virelo-notification-digest",
            ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(minutes=15))]),
        ),
        "virelo-collab-daily": make(
            CollabDailyWorkflow,
            "virelo-collab-daily",
            ScheduleSpec(
                calendars=[ScheduleCalendarSpec(hour=[ScheduleRange(3)], minute=[ScheduleRange(30)])]
            ),
        ),
        "virelo-account-purge": make(
            AccountPurgeSweepWorkflow,
            "virelo-account-purge",
            ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))]),
        ),
    }


async def ensure_schedules(client, task_queue: str) -> None:
    """Create the schedules, or bring existing ones up to date. Never stops the worker from starting."""
    from temporalio.client import ScheduleAlreadyRunningError, ScheduleUpdate

    for sid, sched in schedules(task_queue).items():
        try:
            try:
                await client.create_schedule(sid, sched)
            except ScheduleAlreadyRunningError:
                await client.get_schedule_handle(sid).update(lambda _inp, s=sched: ScheduleUpdate(schedule=s))
        except Exception:
            log.warning("could not create or update schedule %s", sid, exc_info=True)
