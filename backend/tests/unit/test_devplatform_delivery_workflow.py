# SPDX-License-Identifier: AGPL-3.0-or-later
"""The durable webhook delivery workflow: retry schedule, single-attempt pings, activity errors, replay.

Runs against Temporal's in-process time-skipping test server with fake activities (no database, no network).
The test server binary is downloaded by temporalio on first use; the tests are skipped if it is unavailable.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import timedelta

import pytest
from temporalio import activity
from temporalio.client import WorkflowHistory
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from virelo.services import webhooks as wh
from virelo.workflows.webhooks import AttemptInput, AttemptOutcome, WebhookDeliveryWorkflow

QUEUE = "test-webhooks"


@pytest.fixture
async def env():
    try:
        e = await WorkflowEnvironment.start_time_skipping()
    except Exception as exc:  # offline: the test server binary cannot be downloaded
        pytest.skip(f"Temporal test server unavailable: {exc}")
    yield e
    await e.shutdown()


class FakeDeliveries:
    """Stands in for the database: a per-delivery script of outcomes ('ok', 'fail', 'gone', 'error')."""

    def __init__(self, script: list[str], max_attempts: int = len(wh.RETRY_SCHEDULE)) -> None:
        self.script = script
        self.max_attempts = max_attempts
        self.calls: list[int] = []
        self.errors: defaultdict[int, int] = defaultdict(int)
        self.gave_up: list[str] = []

    def activities(self):
        @activity.defn(name="webhook_attempt")
        async def attempt(inp: AttemptInput) -> AttemptOutcome:
            step = self.script[min(inp.attempt_no, len(self.script)) - 1]
            if step == "error":
                self.errors[inp.attempt_no] += 1
                raise RuntimeError("database unreachable")
            self.calls.append(inp.attempt_no)
            final = step in ("ok", "gone") or inp.attempt_no >= self.max_attempts
            status = "succeeded" if step == "ok" else ("failed" if final else "retrying")
            return AttemptOutcome(final, status, self.max_attempts)

        @activity.defn(name="webhook_give_up")
        async def give_up(delivery_id: str) -> None:
            self.gave_up.append(delivery_id)

        return [attempt, give_up]


async def _run(env: WorkflowEnvironment, fake: FakeDeliveries) -> tuple[str, timedelta, WorkflowHistory]:
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[WebhookDeliveryWorkflow], activities=fake.activities()
    ):
        handle = await env.client.start_workflow(
            WebhookDeliveryWorkflow.run, str(uuid.uuid4()), id=f"wd-{uuid.uuid4()}", task_queue=QUEUE
        )
        result = await handle.result()
        history = await handle.fetch_history()
    # Workflow time as recorded by the server (skipped time included).
    first, last = history.events[0].event_time, history.events[-1].event_time
    elapsed = last.ToDatetime() - first.ToDatetime()
    return result, elapsed, history


async def test_retries_with_growing_delays_until_success(env):
    fake = FakeDeliveries(["fail", "fail", "fail", "ok"])
    result, elapsed, history = await _run(env, fake)
    assert result == "succeeded"
    assert fake.calls == [1, 2, 3, 4]
    waited = sum(wh.RETRY_SCHEDULE[1:4])  # 30 s + 2 min + 10 min
    assert timedelta(seconds=waited) <= elapsed < timedelta(seconds=waited + 60)
    # The recorded history replays without non-determinism errors.
    await Replayer(workflows=[WebhookDeliveryWorkflow]).replay_workflow(history)


async def test_gives_up_after_the_whole_schedule(env):
    fake = FakeDeliveries(["fail"])
    result, elapsed, history = await _run(env, fake)
    assert result == "failed"
    assert fake.calls == list(range(1, len(wh.RETRY_SCHEDULE) + 1))
    assert elapsed >= timedelta(seconds=sum(wh.RETRY_SCHEDULE))
    assert fake.gave_up == []  # every attempt recorded its own outcome
    await Replayer(workflows=[WebhookDeliveryWorkflow]).replay_workflow(history)


async def test_single_attempt_delivery_is_not_retried(env):
    fake = FakeDeliveries(["fail"], max_attempts=1)  # pings and manual redeliveries
    result, _, _ = await _run(env, fake)
    assert result == "failed" and fake.calls == [1]


async def test_gone_stops_immediately(env):
    fake = FakeDeliveries(["gone"])
    result, _, _ = await _run(env, fake)
    assert result == "failed" and fake.calls == [1]


async def test_activity_errors_do_not_strand_the_delivery(env):
    # Attempt 1 cannot reach the database at all (every activity retry fails); attempt 2 succeeds.
    fake = FakeDeliveries(["error", "ok"])
    result, _, history = await _run(env, fake)
    assert result == "succeeded" and fake.calls == [2]
    assert fake.errors[1] == 5  # the activity retry policy was used up first
    await Replayer(workflows=[WebhookDeliveryWorkflow]).replay_workflow(history)


async def test_activity_errors_on_the_last_attempt_close_the_delivery(env):
    fake = FakeDeliveries(["error"], max_attempts=1)
    result, _, _ = await _run(env, fake)
    # Never got an outcome, so the workflow walks the default schedule, then marks the row failed.
    assert result == "failed"
    assert len(fake.gave_up) == 1
