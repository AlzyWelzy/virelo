# SPDX-License-Identifier: AGPL-3.0-or-later
"""Durable scheduling and publishing of social posts.

`SocialPost` (one per post, id `social-post-<post id>`) waits on a durable timer until the post is due, then
publishes it to every target account in parallel. It never trusts its own idea of the schedule: each time it
wakes it asks the database (`social_plan`), so rescheduling, unscheduling, approvals and the workspace kill switch
take effect through a `changed` signal (or at the latest when the timer next fires). Per target, transient
failures are retried with growing delays; rate limits (the account's policy or the platform's) make it wait
without using up attempts; a paused workspace holds publishing until it is resumed.

`SocialTokenRefresh` (every 30 minutes) refreshes tokens before they expire; `SocialMetrics` (daily) and
`SocialMetricsNow` (on request) read engagement; `SocialRecover` (every 15 minutes) settles posts left in
"publishing" by a scheduler that no longer runs.

Publishing one target is claimed on its row (status "publishing" plus a claim token and time, under a lock on
the account row): a second attempt never sends a target another attempt may be sending, and the account's rate
policy counts posts that are being published right now.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from virelo.social.activities import (
        Begin,
        MetricsIn,
        Plan,
        TargetIn,
        TargetOut,
        social_begin,
        social_collect_metrics,
        social_fail_target,
        social_finish,
        social_plan,
        social_publish_target,
        social_recover_stuck,
        social_refresh_tokens,
    )

log = logging.getLogger("virelo.social.workflow")

DB = dict(
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy=RetryPolicy(
        maximum_attempts=10, initial_interval=timedelta(seconds=2), maximum_interval=timedelta(minutes=1)
    ),
)
# The publish activity records its own outcome; Temporal only retries it when the worker itself died.
PUBLISH = dict(
    start_to_close_timeout=timedelta(minutes=45),
    heartbeat_timeout=timedelta(minutes=10),
    retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=10)),
)
MAINTENANCE = dict(
    start_to_close_timeout=timedelta(hours=1),
    heartbeat_timeout=timedelta(minutes=10),
    retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=30)),
)
# Seconds before attempt 2, 3, 4, 5.
RETRY_DELAYS: tuple[int, ...] = (30, 120, 600, 1800)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
MAX_WAITS = 200  # rate-limit or pause waits per target before giving up


@workflow.defn(name="SocialPost")
class SocialPostWorkflow:
    def __init__(self) -> None:
        self._changed = False

    @workflow.signal
    def changed(self) -> None:
        self._changed = True

    async def _sleep(self, seconds: float) -> None:
        """Wait, but wake early when the post changes."""
        self._changed = False
        try:
            await workflow.wait_condition(lambda: self._changed, timeout=timedelta(seconds=max(1.0, seconds)))
        except TimeoutError:
            pass

    @workflow.run
    async def run(self, post_id: str) -> str:
        while True:
            plan: Plan = await workflow.execute_activity(social_plan, post_id, **DB)
            if plan.action == "stop":
                return plan.reason
            if plan.action == "wait":
                await self._sleep(plan.wait_s)
                if workflow.info().is_continue_as_new_suggested():
                    workflow.continue_as_new(post_id)
                continue
            begin: Begin = await workflow.execute_activity(social_begin, post_id, **DB)
            if begin.reason in ("paused", "not due"):
                continue
            if begin.reason:  # deleted, unscheduled or already finished
                return begin.reason
            break
        await asyncio.gather(*(self._target(t) for t in begin.targets))
        return await workflow.execute_activity(social_finish, post_id, **DB)

    async def _target(self, target_id: str) -> str:
        attempt, waits = 1, 0
        while True:
            try:
                out: TargetOut = await workflow.execute_activity(
                    social_publish_target, TargetIn(target_id, attempt), **PUBLISH
                )
            except ActivityError:
                out = TargetOut("retry", error="the publishing activity failed")
            if out.status in ("published", "failed", "stopped", "skipped"):
                return out.status
            # busy: another attempt holds the target (it may be sending it right now); wait for it.
            if out.status in ("rate_limited", "paused", "busy"):
                waits += 1
                if waits > MAX_WAITS:
                    break
                await self._sleep(out.wait_s)
                continue
            # retry
            if attempt >= MAX_ATTEMPTS:
                break
            await workflow.sleep(timedelta(seconds=RETRY_DELAYS[attempt - 1]))
            attempt += 1
        await workflow.execute_activity(social_fail_target, TargetIn(target_id, attempt), **DB)
        return "failed"


@workflow.defn(name="SocialTokenRefresh")
class SocialTokenRefreshWorkflow:
    @workflow.run
    async def run(self) -> dict:
        return await workflow.execute_activity(social_refresh_tokens, **MAINTENANCE)


@workflow.defn(name="SocialRecover")
class SocialRecoverWorkflow:
    """Settles posts left in "publishing" by a scheduler that no longer runs."""

    @workflow.run
    async def run(self) -> dict:
        return await workflow.execute_activity(social_recover_stuck, **MAINTENANCE)


@workflow.defn(name="SocialMetrics")
class SocialMetricsWorkflow:
    @workflow.run
    async def run(self, inp: MetricsIn | None = None) -> dict:
        return await workflow.execute_activity(social_collect_metrics, inp or MetricsIn(), **MAINTENANCE)


SOCIAL_WORKFLOWS = [
    SocialPostWorkflow,
    SocialTokenRefreshWorkflow,
    SocialMetricsWorkflow,
    SocialRecoverWorkflow,
]


def schedules(task_queue: str) -> dict:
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

    def make(wf, sid: str, spec: ScheduleSpec, *args) -> Schedule:
        return Schedule(
            action=ScheduleActionStartWorkflow(wf.run, *args, id=sid, task_queue=task_queue),
            spec=spec,
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        )

    return {
        "virelo-social-token-refresh": make(
            SocialTokenRefreshWorkflow,
            "virelo-social-token-refresh",
            ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(minutes=30))]),
        ),
        "virelo-social-recover": make(
            SocialRecoverWorkflow,
            "virelo-social-recover",
            ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(minutes=15))]),
        ),
        "virelo-social-metrics": make(
            SocialMetricsWorkflow,
            "virelo-social-metrics",
            ScheduleSpec(
                calendars=[ScheduleCalendarSpec(hour=[ScheduleRange(4)], minute=[ScheduleRange(15)])]
            ),
            MetricsIn(),
        ),
    }


async def ensure_schedules(client, task_queue: str) -> None:
    """Create or update the social schedules. Never stops the worker from starting."""
    from temporalio.client import ScheduleAlreadyRunningError, ScheduleUpdate

    for sid, sched in schedules(task_queue).items():
        try:
            try:
                await client.create_schedule(sid, sched)
            except ScheduleAlreadyRunningError:
                await client.get_schedule_handle(sid).update(lambda _inp, s=sched: ScheduleUpdate(schedule=s))
        except Exception:
            log.warning("could not create or update schedule %s", sid, exc_info=True)
