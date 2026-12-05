# SPDX-License-Identifier: AGPL-3.0-or-later
"""Durable webhook delivery: one workflow per delivery, retried with growing delays for about a day.

The workflow only sleeps and calls `webhook_attempt`; every side effect (the HTTP request, the delivery log,
the auto-disable rule) lives in that activity. A worker restart in the middle of the retry schedule resumes
where it stopped. Delivery is at-least-once: if a worker dies after the receiver answered but before the
outcome was saved, the attempt is repeated, so receivers should de-duplicate on the event id.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from sqlalchemy import func

    from virelo.db import db_session
    from virelo.db.models_devplatform import Webhook, WebhookDelivery
    from virelo.services import webhooks as wh
    from virelo.services.audit import audit

TERMINAL = ("succeeded", "failed", "cancelled")


@dataclass
class AttemptInput:
    delivery_id: str
    attempt_no: int


@dataclass
class AttemptOutcome:
    done: bool
    status: str
    max_attempts: int


@activity.defn
async def webhook_attempt(inp: AttemptInput) -> AttemptOutcome:
    did = uuid.UUID(inp.delivery_id)
    async with db_session(is_admin=True) as s:
        d = await s.get(WebhookDelivery, did, with_for_update=True)
        if d is None:
            return AttemptOutcome(True, "missing", 0)
        if d.status in TERMINAL:
            return AttemptOutcome(True, d.status, d.max_attempts)
        hook = await s.get(Webhook, d.webhook_id)
        if hook is None or not hook.active:
            d.status, d.error, d.finished_at = "cancelled", "The webhook was disabled or deleted.", func.now()
            d.next_attempt_at = None
            return AttemptOutcome(True, "cancelled", d.max_attempts)
        url, payload, max_attempts = hook.url, dict(d.payload), d.max_attempts
        secret = wh.decrypt_secret(hook.id, hook.secret_enc)
        d.status = "retrying" if inp.attempt_no > 1 else "pending"

    res = await wh.attempt(url, secret, payload, delivery_id=inp.delivery_id, attempt_no=inp.attempt_no)

    final = res.ok or res.permanent or inp.attempt_no >= max_attempts
    async with db_session(is_admin=True) as s:
        d = await s.get(WebhookDelivery, did, with_for_update=True)
        hook = await s.get(Webhook, d.webhook_id) if d else None
        if d is None:
            return AttemptOutcome(True, "missing", max_attempts)
        d.attempts = max(d.attempts, inp.attempt_no)
        d.response_status, d.response_body, d.error = res.status, res.body, res.error
        d.duration_ms, d.last_attempt_at = res.duration_ms, func.now()
        if res.ok:
            d.status, d.finished_at, d.next_attempt_at = "succeeded", func.now(), None
            if hook is not None:
                hook.failure_count, hook.last_success_at = 0, func.now()
            return AttemptOutcome(True, "succeeded", max_attempts)
        if hook is not None:
            hook.last_failure_at = func.now()
        if not final:
            delay = wh.RETRY_SCHEDULE[min(inp.attempt_no, len(wh.RETRY_SCHEDULE) - 1)]
            d.status = "retrying"
            d.next_attempt_at = func.now() + timedelta(seconds=delay)
            return AttemptOutcome(False, "retrying", max_attempts)
        d.status, d.finished_at, d.next_attempt_at = "failed", func.now(), None
        if res.refused and hook is not None and hook.active:
            # The URL is no longer allowed (an http:// URL on the public internet, or a host that now resolves
            # to an internal address): switch the webhook off with the reason, keep it for the owner to fix.
            hook.active = False
            hook.disabled_reason = f"Switched off: {res.error.removeprefix('Not sent: ')}"[:1000]
            await audit(
                s,
                "webhook.auto_disable",
                actor=None,
                target_type="webhook",
                target_id=hook.id,
                workspace_id=hook.workspace_id,
                reason="url_refused",
            )
            return AttemptOutcome(True, "failed", max_attempts)
        # Only automatic deliveries (with retries) count towards switching a webhook off; a failed manual
        # redelivery or test ping does not.
        if hook is not None and max_attempts > 1 and hook.active:
            hook.failure_count += 1
            if hook.failure_count >= wh.AUTO_DISABLE_AFTER:
                hook.active = False
                hook.disabled_reason = (
                    f"Switched off automatically after {hook.failure_count} deliveries in a row failed "
                    f"(last error: {res.error or 'unknown'})."
                )[:1000]
                await audit(
                    s,
                    "webhook.auto_disable",
                    actor=None,
                    target_type="webhook",
                    target_id=hook.id,
                    workspace_id=hook.workspace_id,
                    failures=hook.failure_count,
                )
        return AttemptOutcome(True, "failed", max_attempts)


@activity.defn
async def webhook_give_up(delivery_id: str) -> None:
    """Close a delivery whose attempts errored out without recording an outcome."""
    async with db_session(is_admin=True) as s:
        d = await s.get(WebhookDelivery, uuid.UUID(delivery_id), with_for_update=True)
        if d is not None and d.status not in TERMINAL:
            d.status, d.finished_at, d.next_attempt_at = "failed", func.now(), None
            d.error = d.error or "Delivery could not be completed."


ATTEMPT_ACTIVITY = dict(
    start_to_close_timeout=timedelta(seconds=90),
    retry_policy=RetryPolicy(maximum_attempts=5, initial_interval=timedelta(seconds=5)),
)


@workflow.defn(name="WebhookDelivery")
class WebhookDeliveryWorkflow:
    def __init__(self) -> None:
        # Learned from the first recorded outcome (1 for pings and redeliveries).
        self._max_attempts = len(wh.RETRY_SCHEDULE)

    @workflow.run
    async def run(self, delivery_id: str) -> str:
        # Deterministic: the only inputs are activity results and the constant retry schedule; time passes
        # only through workflow.sleep.
        n = 1
        out = await self._attempt(delivery_id, n)
        while not out.done and n < out.max_attempts:
            await workflow.sleep(timedelta(seconds=wh.RETRY_SCHEDULE[min(n, len(wh.RETRY_SCHEDULE) - 1)]))
            n += 1
            out = await self._attempt(delivery_id, n)
        if not out.done:  # the last attempt could not even record its outcome (database down)
            await self._give_up(delivery_id)
            return "failed"
        return out.status

    async def _attempt(self, delivery_id: str, n: int) -> AttemptOutcome:
        try:
            out: AttemptOutcome = await workflow.execute_activity(
                webhook_attempt, AttemptInput(delivery_id, n), **ATTEMPT_ACTIVITY
            )
        except ActivityError:
            # The activity itself kept failing (e.g. the database was unreachable): count it as a failed
            # attempt and carry on with the schedule instead of failing the workflow with the row stuck.
            workflow.logger.warning("webhook attempt %s of delivery %s errored", n, delivery_id)
            return AttemptOutcome(False, "retrying", self._max_attempts)
        if out.max_attempts:
            self._max_attempts = out.max_attempts
        return out

    async def _give_up(self, delivery_id: str) -> None:
        try:
            await workflow.execute_activity(webhook_give_up, delivery_id, **ATTEMPT_ACTIVITY)
        except ActivityError:
            workflow.logger.error("could not mark webhook delivery %s as failed", delivery_id)


WEBHOOK_WORKFLOWS = [WebhookDeliveryWorkflow]
WEBHOOK_ACTIVITIES = [webhook_attempt, webhook_give_up]
