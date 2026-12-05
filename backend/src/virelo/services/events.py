# SPDX-License-Identifier: AGPL-3.0-or-later
"""The internal event bus.

`emit_event(workspace_id, type, data)` records a workspace event and fans it out to every active webhook of
that workspace whose filter matches, as one delivery row plus one durable delivery workflow per webhook.

Call it *after* the change it describes has been committed (an event must never describe something that
was rolled back). From inside an open transaction, use `emit_on_commit(session, ...)`, which emits once
that transaction commits and never if it rolls back.

Emitting never raises: a broken webhook configuration, or Temporal being briefly unavailable, must not make
the operation that produced the event fail. Deliveries that could not be started stay `pending` and can be
redelivered from the API.
"""

from __future__ import annotations

import asyncio
import logging
import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, event, select

from virelo.db import db_session

log = logging.getLogger("virelo.events")

# Every event type the platform emits. Other features add theirs here (name -> description).
EVENT_TYPES: dict[str, str] = {
    "run.succeeded": "An agent run (chat turn) finished and its answer was saved",
    "run.failed": "An agent run failed",
    "run.cancelled": "An agent run was cancelled",
    "job.succeeded": "A background job finished successfully",
    "job.failed": "A background job failed after its retries",
    "job.cancelled": "A background job was cancelled",
    "asset.created": "A file was uploaded or generated",
    "knowledge.document.ready": "A knowledge document was indexed and is searchable",
    "knowledge.document.failed": "Indexing a knowledge document failed",
    "hub.package.installed": "A Community Hub package was installed or updated in the workspace",
    "social.post.published": "A social media post was published to one account",
    "social.post.failed": "Publishing a social media post to one account failed",
    "webhook.ping": "A test event sent from the webhook settings (only to that webhook)",
}

EVENT_RETENTION = timedelta(days=30)
MAX_DATA_BYTES = 64 * 1024

# Background emissions scheduled by emit_on_commit (kept referenced so they are not garbage collected).
_pending: set[asyncio.Task] = set()


def validate_filters(filters: list[str]) -> list[str]:
    """Normalise webhook event filters; raises ValueError naming the first unknown filter."""
    out: list[str] = []
    for raw in filters:
        f = raw.strip()
        if not f:
            continue
        if f == "*":
            pass
        elif f.endswith(".*"):
            prefix = f[:-1]  # keep the dot: "job." must not match "jobs.x"
            if not any(t.startswith(prefix) for t in EVENT_TYPES):
                raise ValueError(f"No event type starts with '{prefix}'")
        elif f not in EVENT_TYPES:
            raise ValueError(f"Unknown event type '{f}'")
        if f not in out:
            out.append(f)
    if not out:
        raise ValueError("Choose at least one event type (or '*' for all)")
    return out


def matches(filters: list[str], event_type: str) -> bool:
    """True if a webhook with these filters wants this event. Pings are only sent explicitly."""
    if event_type == "webhook.ping":
        return False
    for f in filters or ():
        if f == "*" or f == event_type or (f.endswith(".*") and event_type.startswith(f[:-1])):
            return True
    return False


def envelope(event_id: uuid.UUID, workspace_id: uuid.UUID, type_: str, data: dict, at: datetime) -> dict:
    """The JSON document a webhook receives (and the SDKs parse)."""
    return {
        "id": str(event_id),
        "type": type_,
        "created_at": at.isoformat(),
        "workspace_id": str(workspace_id),
        "data": data,
    }


def _bounded(data: dict[str, Any]) -> dict[str, Any]:
    import json

    raw = json.dumps(data, default=str)
    if len(raw) <= MAX_DATA_BYTES:
        return json.loads(raw)
    # Drop the bulkiest values first; ids and statuses are always small and survive.
    trimmed = {k: v for k, v in json.loads(raw).items() if len(json.dumps(v)) < 2048}
    trimmed["truncated"] = True
    return trimmed


async def emit_event(
    workspace_id: uuid.UUID | str | None, type_: str, data: dict[str, Any] | None = None
) -> uuid.UUID | None:
    """Record an event and queue webhook deliveries for it. Returns the event id (None if it failed)."""
    from virelo.db.models_devplatform import Webhook, WorkspaceEvent
    from virelo.services import webhooks as wh

    if workspace_id is None:  # installation-level work (no workspace) has no subscribers
        return None
    ws = workspace_id if isinstance(workspace_id, uuid.UUID) else uuid.UUID(str(workspace_id))
    ids: list[uuid.UUID] = []
    try:
        payload = _bounded(dict(data or {}))
        async with db_session(is_admin=True) as s:
            ev = WorkspaceEvent(workspace_id=ws, type=type_, data=payload)
            s.add(ev)
            await s.flush()
            await s.refresh(ev)
            hooks = (
                await s.scalars(select(Webhook).where(Webhook.workspace_id == ws, Webhook.active.is_(True)))
            ).all()
            body = envelope(ev.id, ws, type_, payload, ev.created_at or datetime.now(UTC))
            deliveries = [
                wh.new_delivery(h, body, event_id=ev.id)
                for h in hooks
                if matches(list(h.events or []), type_)
            ]
            for d in deliveries:
                s.add(d)
            await s.flush()
            ids = [d.id for d in deliveries]
            if random.random() < 0.01:  # occasional, cheap retention sweep for this workspace
                cutoff = datetime.now(UTC) - EVENT_RETENTION
                await s.execute(
                    delete(WorkspaceEvent).where(
                        WorkspaceEvent.workspace_id == ws, WorkspaceEvent.created_at < cutoff
                    )
                )
                await wh.prune_deliveries(s, ws, cutoff)
            event_id = ev.id
    except Exception:
        log.exception("could not record event %s for workspace %s", type_, ws)
        return None
    for did in ids:
        await wh.start_delivery(did)
    return event_id


def emit_on_commit(session, workspace_id: uuid.UUID | str, type_: str, data: dict[str, Any]) -> None:
    """Emit the event once `session`'s transaction commits (never if it rolls back)."""
    sync = getattr(session, "sync_session", session)

    def _after_commit(_sess) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(emit_event(workspace_id, type_, data))
        _pending.add(task)
        task.add_done_callback(_pending.discard)

    event.listen(sync, "after_commit", _after_commit, once=True)


async def drain_pending(timeout: float = 10.0) -> None:
    """Wait for background emissions (tests, graceful shutdown)."""
    if _pending:
        await asyncio.wait(set(_pending), timeout=timeout)
