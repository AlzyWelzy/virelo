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
        archive_idle_sessions,
        clean_storage,
        expire_exports,
        fail_export,
        fill_asset_digest,
        prune_history,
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
    """Retention (old conversations; run, approval and invocation history), export expiry, and storage clean-up
    (abandoned uploads, missing file digests, knowledge documents whose file is gone)."""

    @workflow.run
    async def run(self) -> dict:
        kept = await workflow.execute_activity(apply_retention, **MAINTENANCE)
        expired = await workflow.execute_activity(expire_exports, **MAINTENANCE)
        out = {"retention": kept, "exports": expired}
        if workflow.patched("harden-content-r2-maintenance"):
            out["history"] = await workflow.execute_activity(prune_history, **MAINTENANCE)
            out["storage"] = await workflow.execute_activity(clean_storage, **MAINTENANCE)
        if workflow.patched("coding-sessions-idle-archive"):
            out["sessions"] = await workflow.execute_activity(archive_idle_sessions, **MAINTENANCE)
        return out


@workflow.defn(name="AssetDigest")
class AssetDigestWorkflow:
    """SHA-256 of a file finished by a chunked upload, computed off the request path."""

    @workflow.run
    async def run(self, asset_id: str) -> str:
        return await workflow.execute_activity(
            fill_asset_digest,
            asset_id,
            start_to_close_timeout=timedelta(hours=3),
            heartbeat_timeout=timedelta(minutes=5),
            retry_policy=RetryPolicy(maximum_attempts=5, initial_interval=timedelta(seconds=30)),
        )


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
    AssetDigestWorkflow,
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
