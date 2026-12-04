# SPDX-License-Identifier: AGPL-3.0-or-later
"""Your notifications: list, unread count (also as Server-Sent Events), mark read, preferences."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update
from sse_starlette.sse import EventSourceResponse

from virelo.api.deps import Principal, current_principal, load_principal
from virelo.collab.notifications import TYPES, get_prefs, merge_prefs, notification_out, unread_count
from virelo.db import db_session
from virelo.db.models import User
from virelo.db.models_collab import Notification, NotificationPrefs

router = APIRouter(prefix="/notifications", tags=["notifications"])

STREAM_POLL_S = 5.0
STREAM_RECHECK_S = 60.0  # how often an open stream re-validates the session or API key
STREAM_MAX_S = 15 * 60.0  # then the browser's EventSource reconnects (and authenticates again)


def _visible():
    return func.coalesce(Notification.data["hidden"].astext, "false") != "true"


@router.get("")
async def list_notifications(
    unread: bool = False,
    limit: int = 30,
    before: datetime | None = None,
    p: Principal = Depends(current_principal),
) -> dict:
    async with db_session(p.user.id) as s:
        q = select(Notification).where(Notification.user_id == p.user.id, _visible())
        if unread:
            q = q.where(Notification.read_at.is_(None))
        if before:
            q = q.where(Notification.created_at < before)
        rows = (
            await s.scalars(q.order_by(Notification.created_at.desc()).limit(max(1, min(limit, 100))))
        ).all()
        actor_ids = {n.actor_id for n in rows if n.actor_id}
        actors = (
            {u.id: u for u in (await s.scalars(select(User).where(User.id.in_(actor_ids)))).all()}
            if actor_ids
            else {}
        )
        count = await unread_count(s, p.user.id)
    return {
        "items": [
            notification_out(
                n,
                {"id": str(a.id), "name": a.name, "email": a.email}
                if (a := actors.get(n.actor_id))
                else None,
            )
            for n in rows
        ],
        "unread": count,
    }


@router.get("/unread-count")
async def get_unread_count(p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return {"unread": await unread_count(s, p.user.id)}


@router.get("/stream")
async def stream(request: Request, p: Principal = Depends(current_principal)):
    """SSE: `{"unread": n}` now and whenever the count changes. Clients can fall back to polling."""

    async def gen():
        last = None
        loop = asyncio.get_running_loop()
        started = checked = loop.time()
        while not await request.is_disconnected():
            now = loop.time()
            if now - started > STREAM_MAX_S:
                return
            if now - checked > STREAM_RECHECK_S:
                # Signed out, session revoked or account scheduled for deletion: stop streaming.
                again = await load_principal(request)
                if again is None or again.user.id != p.user.id or not again.mfa_ok:
                    return
                checked = now
            async with db_session(p.user.id) as s:
                n = await unread_count(s, p.user.id)
            if n != last:
                last = n
                yield {"event": "unread", "data": json.dumps({"unread": n})}
            await asyncio.sleep(STREAM_POLL_S)

    return EventSourceResponse(gen(), ping=20)


async def _mine(s, notification_id: uuid.UUID, p: Principal) -> Notification:
    n = await s.get(Notification, notification_id)
    if n is None or n.user_id != p.user.id:
        raise HTTPException(404, "Not found")
    return n


@router.post("/{notification_id}/read")
async def mark_read(
    notification_id: uuid.UUID, read: bool = True, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        n = await _mine(s, notification_id, p)
        n.read_at = (n.read_at or datetime.now(UTC)) if read else None
        await s.flush()
        return {"ok": True, "unread": await unread_count(s, p.user.id)}


@router.post("/read-all")
async def mark_all_read(p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        await s.execute(
            update(Notification)
            .where(Notification.user_id == p.user.id, Notification.read_at.is_(None))
            .values(read_at=datetime.now(UTC))
        )
    return {"ok": True, "unread": 0}


@router.delete("/{notification_id}", status_code=204)
async def delete_notification(notification_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        await _mine(s, notification_id, p)
        await s.execute(delete(Notification).where(Notification.id == notification_id))


# ---------------------------------------------------------------------------- preferences


class ChannelPrefs(BaseModel):
    in_app: bool
    email: bool


class PrefsIn(BaseModel):
    prefs: dict[str, ChannelPrefs]


def _prefs_out(prefs: dict[str, dict[str, bool]]) -> dict:
    return {
        "types": [
            {"type": k, "label": t.label, "description": t.description, **prefs[k]} for k, t in TYPES.items()
        ],
        "email_digest_minutes": 15,
    }


@router.get("/preferences")
async def get_preferences(p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return _prefs_out(await get_prefs(s, p.user.id))


@router.put("/preferences")
async def put_preferences(body: PrefsIn, p: Principal = Depends(current_principal)) -> dict:
    unknown = set(body.prefs) - set(TYPES)
    if unknown:
        raise HTTPException(422, f"Unknown notification types: {', '.join(sorted(unknown))}")
    async with db_session(p.user.id) as s:
        row = await s.get(NotificationPrefs, p.user.id)
        if row is None:
            row = NotificationPrefs(user_id=p.user.id, prefs={})
            s.add(row)
        merged = merge_prefs({**(row.prefs or {}), **{k: v.model_dump() for k, v in body.prefs.items()}})
        row.prefs = merged
        row.updated_at = datetime.now(UTC)
    return _prefs_out(merged)
