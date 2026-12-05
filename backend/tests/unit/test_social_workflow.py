# SPDX-License-Identifier: AGPL-3.0-or-later
"""The durable per-post scheduler: waiting for the due time, rescheduling through a signal, retries with
backoff, rate-limit waits, the kill switch, giving up, and deterministic replay.

Runs against Temporal's in-process time-skipping test server with fake activities (no database, no network).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest
from temporalio import activity
from temporalio.client import WorkflowHistory
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from virelo.social import workflow as wf
from virelo.social.activities import Begin, MetricsIn, Plan, TargetIn, TargetOut

QUEUE = "test-social"


@pytest.fixture
async def env():
    try:
        e = await WorkflowEnvironment.start_time_skipping()
    except Exception as exc:  # offline: the test server binary cannot be downloaded
        pytest.skip(f"Temporal test server unavailable: {exc}")
    yield e
    await e.shutdown()


class FakePost:
    """Stands in for the database row of one post and its targets."""

    def __init__(self, *, plans: list[Plan], targets: dict[str, list[str]], begin: list[Begin] | None = None):
        self.plans = plans
        self.targets = targets  # target id -> scripted statuses per call
        self.begins = begin or []
        self.plan_calls = 0
        self.publish_calls: list[TargetIn] = []
        self.failed: list[TargetIn] = []
        self.finished = 0

    def activities(self):
        @activity.defn(name="social_plan")
        async def plan(post_id: str) -> Plan:
            self.plan_calls += 1
            return self.plans.pop(0) if len(self.plans) > 1 else self.plans[0]

        @activity.defn(name="social_begin")
        async def begin(post_id: str) -> Begin:
            if self.begins:
                return self.begins.pop(0)
            return Begin(targets=list(self.targets))

        @activity.defn(name="social_publish_target")
        async def publish(inp: TargetIn) -> TargetOut:
            self.publish_calls.append(inp)
            script = self.targets[inp.target_id]
            step = script.pop(0) if len(script) > 1 else script[0]
            if step == "error":
                raise RuntimeError("worker lost the database")
            if step.startswith(("rate_limited", "paused", "busy")):
                kind, _, wait = step.partition(":")
                return TargetOut(kind, wait_s=float(wait or 60))
            return TargetOut(step)

        @activity.defn(name="social_fail_target")
        async def fail(inp: TargetIn) -> None:
            self.failed.append(inp)

        @activity.defn(name="social_finish")
        async def finish(post_id: str) -> str:
            self.finished += 1
            return "published" if not self.failed else "failed"

        return [plan, begin, publish, fail, finish]


def _elapsed(history: WorkflowHistory) -> timedelta:
    first, last = history.events[0].event_time, history.events[-1].event_time
    return last.ToDatetime() - first.ToDatetime()


async def _run(env, fake: FakePost, during=None) -> tuple[str, timedelta, WorkflowHistory]:
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[wf.SocialPostWorkflow], activities=fake.activities()
    ):
        handle = await env.client.start_workflow(
            wf.SocialPostWorkflow.run, str(uuid.uuid4()), id=f"social-post-{uuid.uuid4()}", task_queue=QUEUE
        )
        if during:
            await during(handle)
        result = await handle.result()
        history = await handle.fetch_history()
    return result, _elapsed(history), history


async def test_waits_until_due_then_publishes_all_targets(env):
    fake = FakePost(plans=[Plan("wait", 3600, "scheduled"), Plan("publish")],
                    targets={"t1": ["published"], "t2": ["published"]})  # fmt: skip
    result, elapsed, history = await _run(env, fake)
    assert result == "published"
    assert elapsed >= timedelta(hours=1)
    assert sorted(c.target_id for c in fake.publish_calls) == ["t1", "t2"]
    assert fake.finished == 1 and not fake.failed
    await Replayer(workflows=[wf.SocialPostWorkflow]).replay_workflow(history)


async def test_reschedule_signal_wakes_the_timer_early(env):
    fake = FakePost(plans=[Plan("wait", 7 * 24 * 3600, "scheduled")], targets={"t1": ["published"]})

    async def reschedule(handle):
        for _ in range(200):  # wait until the workflow sleeps on its first plan
            if fake.plan_calls:
                break
            await asyncio.sleep(0.02)
        fake.plans = [Plan("publish")]  # someone moved the post to "now"
        await handle.signal(wf.SocialPostWorkflow.changed)

    result, elapsed, _ = await _run(env, fake, during=reschedule)
    assert result == "published" and elapsed < timedelta(hours=1)
    assert fake.plan_calls == 2


async def test_unscheduled_or_deleted_post_stops_without_publishing(env):
    fake = FakePost(plans=[Plan("stop", reason="draft")], targets={"t1": ["published"]})
    result, _, _ = await _run(env, fake)
    assert result == "draft" and not fake.publish_calls and fake.finished == 0
    # Rescheduled into the future while the timer fired: back to planning, not publishing.
    fake = FakePost(plans=[Plan("publish"), Plan("stop", reason="deleted")], targets={"t1": ["published"]},
                    begin=[Begin(reason="not due")])  # fmt: skip
    result, _, _ = await _run(env, fake)
    assert result == "deleted" and not fake.publish_calls


async def test_paused_workspace_holds_publishing(env):
    fake = FakePost(plans=[Plan("wait", 300, "paused"), Plan("publish")], targets={"t1": ["published"]},
                    begin=[Begin(reason="paused")])  # fmt: skip
    result, elapsed, _ = await _run(env, fake)
    assert result == "published" and elapsed >= timedelta(minutes=5)
    assert fake.plan_calls >= 2


async def test_transient_failures_retry_with_backoff(env):
    fake = FakePost(plans=[Plan("publish")], targets={"t1": ["retry", "retry", "published"]})
    result, elapsed, history = await _run(env, fake)
    assert result == "published"
    assert [c.attempt for c in fake.publish_calls] == [1, 2, 3]
    assert elapsed >= timedelta(seconds=wf.RETRY_DELAYS[0] + wf.RETRY_DELAYS[1])
    await Replayer(workflows=[wf.SocialPostWorkflow]).replay_workflow(history)


async def test_gives_up_after_max_attempts(env):
    fake = FakePost(plans=[Plan("publish")], targets={"t1": ["retry"], "t2": ["published"]})
    result, elapsed, _ = await _run(env, fake)
    assert result == "failed"
    attempts = [c.attempt for c in fake.publish_calls if c.target_id == "t1"]
    assert attempts == list(range(1, wf.MAX_ATTEMPTS + 1))
    assert [f.target_id for f in fake.failed] == ["t1"] and fake.failed[0].attempt == wf.MAX_ATTEMPTS
    assert elapsed >= timedelta(seconds=sum(wf.RETRY_DELAYS))


async def test_rate_limit_waits_without_using_attempts(env):
    fake = FakePost(plans=[Plan("publish")], targets={"t1": ["rate_limited:7200", "published"]})
    result, elapsed, _ = await _run(env, fake)
    assert result == "published" and elapsed >= timedelta(hours=2)
    assert [c.attempt for c in fake.publish_calls] == [1, 1]


async def test_a_target_held_by_another_attempt_waits_without_using_attempts(env):
    fake = FakePost(plans=[Plan("publish")], targets={"t1": ["busy:1800", "busy:600", "published"]})
    result, elapsed, _ = await _run(env, fake)
    assert result == "published" and elapsed >= timedelta(minutes=40)
    assert [c.attempt for c in fake.publish_calls] == [1, 1, 1] and not fake.failed


async def test_activity_crash_counts_as_a_retry(env):
    fake = FakePost(plans=[Plan("publish")], targets={"t1": ["error", "error", "error", "published"]})
    result, _, _ = await _run(env, fake)
    assert result == "published"
    # Temporal retried the crashed activity 3 times (attempt 1), then the workflow moved to attempt 2.
    assert [c.attempt for c in fake.publish_calls] == [1, 1, 1, 2]


async def test_maintenance_workflows_and_schedules(env):
    seen: list = []

    @activity.defn(name="social_refresh_tokens")
    async def refresh() -> dict[str, int]:
        return {"refreshed": 2}

    @activity.defn(name="social_collect_metrics")
    async def metrics(inp: MetricsIn) -> dict[str, int]:
        seen.append(inp)
        return {"posts": 1}

    async with Worker(env.client, task_queue=QUEUE, activities=[refresh, metrics],
                      workflows=[wf.SocialTokenRefreshWorkflow, wf.SocialMetricsWorkflow]):  # fmt: skip
        r = await env.client.execute_workflow(wf.SocialTokenRefreshWorkflow.run, id="r", task_queue=QUEUE)
        m = await env.client.execute_workflow(
            wf.SocialMetricsWorkflow.run, MetricsIn(post_id="p", workspace_id="w"), id="m", task_queue=QUEUE
        )
    assert r == {"refreshed": 2} and m == {"posts": 1} and seen[0].post_id == "p"
    s = wf.schedules("q")
    assert set(s) == {"virelo-social-token-refresh", "virelo-social-metrics", "virelo-social-recover"}
    assert s["virelo-social-recover"].spec.intervals[0].every == timedelta(minutes=15)
    assert s["virelo-social-token-refresh"].spec.intervals[0].every == timedelta(minutes=30)
    cal = s["virelo-social-metrics"].spec.calendars[0]
    assert (cal.hour[0].start, cal.minute[0].start) == (4, 15)
