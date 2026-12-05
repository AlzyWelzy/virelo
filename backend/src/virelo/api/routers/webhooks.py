# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outbound webhooks and the workspace event log.

Workspace owners and admins manage webhooks; members and viewers get 403, and people outside the workspace
get 404. Row-level security enforces the same split in the database: only owners and admins can even read
webhook and delivery rows. A signing secret is shown once (on creation or rotation) and never again.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from virelo.api.deps import Principal, client_ip, current_principal, rate_limit
from virelo.api.routers.workspaces import MANAGERS, my_role
from virelo.db import db_session
from virelo.db.models_devplatform import Webhook, WebhookDelivery, WorkspaceEvent
from virelo.services import webhooks as wh
from virelo.services.audit import audit
from virelo.services.events import EVENT_TYPES, envelope, validate_filters

router = APIRouter(tags=["webhooks"])

MAX_WEBHOOKS_PER_WORKSPACE = 25
MANUAL_SENDS_PER_MINUTE = 20


def hook_out(h: Webhook) -> dict[str, Any]:
    return {
        "id": str(h.id),
        "workspace_id": str(h.workspace_id),
        "name": h.name,
        "url": h.url,
        "events": list(h.events or []),
        "active": h.active,
        "disabled_reason": h.disabled_reason,
        "failure_count": h.failure_count,
        "secret_hint": h.secret_hint,
        "last_success_at": h.last_success_at.isoformat() if h.last_success_at else None,
        "last_failure_at": h.last_failure_at.isoformat() if h.last_failure_at else None,
        "created_at": h.created_at.isoformat() if h.created_at else None,
        "updated_at": h.updated_at.isoformat() if h.updated_at else None,
    }


def delivery_out(d: WebhookDelivery, full: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(d.id),
        "webhook_id": str(d.webhook_id),
        "event_id": str(d.event_id) if d.event_id else None,
        "event_type": d.event_type,
        "status": d.status,
        "attempts": d.attempts,
        "max_attempts": d.max_attempts,
        "response_status": d.response_status,
        "error": d.error,
        "duration_ms": d.duration_ms,
        "redelivery_of": str(d.redelivery_of) if d.redelivery_of else None,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "last_attempt_at": d.last_attempt_at.isoformat() if d.last_attempt_at else None,
        "next_attempt_at": d.next_attempt_at.isoformat() if d.next_attempt_at else None,
        "finished_at": d.finished_at.isoformat() if d.finished_at else None,
    }
    if full:
        out["payload"] = d.payload
        out["response_body"] = d.response_body
    return out


def event_out(e: WorkspaceEvent) -> dict[str, Any]:
    return envelope(e.id, e.workspace_id, e.type, e.data or {}, e.created_at)


async def _manager(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in MANAGERS:
        raise HTTPException(403, "Only workspace owners and admins can manage webhooks.")


async def _hook(s, hook_id: uuid.UUID) -> Webhook:
    h = await s.get(Webhook, hook_id)
    if h is None:  # RLS: other workspaces' webhooks (and, for members, all webhooks) look missing
        raise HTTPException(404, "Webhook not found")
    return h


async def _send_limit(p: Principal) -> None:
    """Manual sends (test pings, redeliveries) are rate limited so a webhook cannot be used to flood a URL."""
    await rate_limit(f"webhook-send:{p.user.id}", MANUAL_SENDS_PER_MINUTE, 60)


async def _checked_url(url: str) -> str:
    try:
        return await wh.check_url(url)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


def _checked_filters(events: list[str]) -> list[str]:
    try:
        return validate_filters(events)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


# ---------------------------------------------------------------------------- catalogue


@router.get("/webhooks/event-types")
async def event_types(p: Principal = Depends(current_principal)) -> list[dict]:
    return [{"type": t, "description": d} for t, d in EVENT_TYPES.items()]


# ---------------------------------------------------------------------------- webhooks


class WebhookIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    events: list[str] = Field(default_factory=lambda: ["*"], max_length=50)
    name: str = Field(default="", max_length=200)
    secret: str | None = Field(default=None, min_length=24, max_length=200)
    active: bool = True


class WebhookPatch(BaseModel):
    url: str | None = Field(default=None, min_length=1, max_length=2000)
    events: list[str] | None = Field(default=None, max_length=50)
    name: str | None = Field(default=None, max_length=200)
    active: bool | None = None


@router.get("/workspaces/{ws_id}/webhooks")
async def list_webhooks(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p)
        rows = (
            await s.scalars(select(Webhook).where(Webhook.workspace_id == ws_id).order_by(Webhook.created_at))
        ).all()
        return [hook_out(h) for h in rows]


@router.post("/workspaces/{ws_id}/webhooks", status_code=201)
async def create_webhook(
    ws_id: uuid.UUID, body: WebhookIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    events = _checked_filters(body.events)
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p)
    url = await _checked_url(body.url)
    secret = body.secret or wh.new_secret()
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p)
        n = await s.scalar(select(func.count()).select_from(Webhook).where(Webhook.workspace_id == ws_id))
        if n >= MAX_WEBHOOKS_PER_WORKSPACE:
            raise HTTPException(409, f"A workspace can have at most {MAX_WEBHOOKS_PER_WORKSPACE} webhooks.")
        hid = uuid.uuid4()
        h = Webhook(
            id=hid,
            workspace_id=ws_id,
            name=body.name.strip(),
            url=url,
            events=events,
            secret_enc=wh.encrypt_secret(hid, secret),
            secret_hint=wh.secret_hint(secret),
            active=body.active,
            disabled_reason="",
            failure_count=0,
            created_by=p.user.id,
        )
        s.add(h)
        await s.flush()
        await s.refresh(h)
        await audit(
            s,
            "webhook.create",
            actor=p.user.id,
            target_type="webhook",
            target_id=h.id,
            workspace_id=ws_id,
            ip=client_ip(request),
            url_host=httpx_host(url),
            events=events,
        )
        # The only time the secret is returned (besides rotation).
        return {**hook_out(h), "secret": secret}


def httpx_host(url: str) -> str:
    import httpx

    try:
        return httpx.URL(url).host
    except Exception:
        return ""


@router.get("/webhooks/{hook_id}")
async def get_webhook(hook_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        h = await _hook(s, hook_id)
        await _manager(s, h.workspace_id, p)
        return hook_out(h)


@router.patch("/webhooks/{hook_id}")
async def update_webhook(
    hook_id: uuid.UUID, body: WebhookPatch, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    events = _checked_filters(body.events) if body.events is not None else None
    # Authorise before resolving the URL, so outsiders cannot use this endpoint as a DNS/SSRF oracle.
    async with db_session(p.user.id) as s:
        h = await _hook(s, hook_id)
        await _manager(s, h.workspace_id, p)
    url = await _checked_url(body.url) if body.url is not None else None
    if url is None and body.active:
        # Switching a webhook back on re-checks its URL: one switched off because it is no longer allowed
        # (an http:// URL on the public internet) must get a new URL first.
        await _checked_url(h.url)
    async with db_session(p.user.id) as s:
        h = await _hook(s, hook_id)
        await _manager(s, h.workspace_id, p)
        changes: dict[str, Any] = {}
        if url is not None and url != h.url:
            h.url = url
            changes["url_host"] = httpx_host(url)
        if events is not None:
            h.events = events
            changes["events"] = events
        if body.name is not None:
            h.name = body.name.strip()
        if body.active is not None and body.active != h.active:
            h.active = body.active
            changes["active"] = body.active
            if body.active:  # re-enabling starts a fresh failure streak
                h.failure_count, h.disabled_reason = 0, ""
            else:
                h.disabled_reason = "Switched off by a workspace administrator."
        h.updated_at = func.now()
        await audit(
            s,
            "webhook.update",
            actor=p.user.id,
            target_type="webhook",
            target_id=h.id,
            workspace_id=h.workspace_id,
            ip=client_ip(request),
            **changes,
        )
        await s.flush()
        await s.refresh(h)
        return hook_out(h)


@router.delete("/webhooks/{hook_id}", status_code=204)
async def delete_webhook(
    hook_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        h = await _hook(s, hook_id)
        await _manager(s, h.workspace_id, p)
        await s.delete(h)  # deliveries go with it; running delivery workflows stop at their next attempt
        await audit(
            s,
            "webhook.delete",
            actor=p.user.id,
            target_type="webhook",
            target_id=hook_id,
            workspace_id=h.workspace_id,
            ip=client_ip(request),
        )


@router.post("/webhooks/{hook_id}/rotate-secret")
async def rotate_secret(
    hook_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    secret = wh.new_secret()
    async with db_session(p.user.id) as s:
        h = await _hook(s, hook_id)
        await _manager(s, h.workspace_id, p)
        h.secret_enc, h.secret_hint, h.updated_at = (
            wh.encrypt_secret(h.id, secret),
            wh.secret_hint(secret),
            func.now(),
        )
        await audit(
            s,
            "webhook.rotate_secret",
            actor=p.user.id,
            target_type="webhook",
            target_id=h.id,
            workspace_id=h.workspace_id,
            ip=client_ip(request),
        )
        await s.flush()
        await s.refresh(h)
        return {**hook_out(h), "secret": secret}


@router.post("/webhooks/{hook_id}/ping", status_code=202)
async def ping(hook_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    """Send a `webhook.ping` event to this webhook only (one attempt, no retries)."""
    async with db_session(p.user.id) as s:
        h = await _hook(s, hook_id)
        await _manager(s, h.workspace_id, p)
        await _send_limit(p)
        if not h.active:
            raise HTTPException(409, "Switch the webhook on before sending a test event.")
        body = envelope(
            uuid.uuid4(),
            h.workspace_id,
            "webhook.ping",
            {"webhook_id": str(h.id), "message": "Test event from Virelo", "requested_by": str(p.user.id)},
            datetime.now(UTC),
        )
        d = wh.new_delivery(h, body, created_by=p.user.id, max_attempts=1)
        s.add(d)
        await s.flush()
        await s.refresh(d)
        out = delivery_out(d, full=True)
    if not await wh.start_delivery(d.id):
        raise HTTPException(503, "The delivery system is unavailable right now; try again shortly.")
    return out


# ---------------------------------------------------------------------------- deliveries


@router.get("/webhooks/{hook_id}/deliveries")
async def list_deliveries(
    hook_id: uuid.UUID,
    status: str | None = None,
    event_type: str | None = None,
    limit: int = 50,
    before: datetime | None = None,
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        h = await _hook(s, hook_id)
        await _manager(s, h.workspace_id, p)
        q = select(WebhookDelivery).where(WebhookDelivery.webhook_id == hook_id)
        if status:
            q = q.where(WebhookDelivery.status == status)
        if event_type:
            q = q.where(WebhookDelivery.event_type == event_type)
        if before:
            q = q.where(WebhookDelivery.created_at < before)
        rows = (
            await s.scalars(q.order_by(WebhookDelivery.created_at.desc()).limit(max(1, min(limit, 200))))
        ).all()
        return [delivery_out(d) for d in rows]


async def _delivery(s, delivery_id: uuid.UUID, p: Principal) -> WebhookDelivery:
    d = await s.get(WebhookDelivery, delivery_id)
    if d is None:
        raise HTTPException(404, "Delivery not found")
    await _manager(s, d.workspace_id, p)
    return d


@router.get("/webhook-deliveries/{delivery_id}")
async def get_delivery(delivery_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return delivery_out(await _delivery(s, delivery_id, p), full=True)


@router.post("/webhook-deliveries/{delivery_id}/redeliver", status_code=202)
async def redeliver(
    delivery_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Send the same event again, now, as a new delivery with a single attempt."""
    async with db_session(p.user.id) as s:
        old = await _delivery(s, delivery_id, p)
        await _send_limit(p)
        h = await _hook(s, old.webhook_id)
        if not h.active:
            raise HTTPException(409, "Switch the webhook on before redelivering.")
        d = wh.new_delivery(
            h,
            dict(old.payload),
            event_id=old.event_id,
            created_by=p.user.id,
            redelivery_of=old.id,
            max_attempts=1,
        )
        s.add(d)
        await audit(
            s,
            "webhook.redeliver",
            actor=p.user.id,
            target_type="webhook_delivery",
            target_id=old.id,
            workspace_id=h.workspace_id,
            ip=client_ip(request),
        )
        await s.flush()
        await s.refresh(d)
        out = delivery_out(d, full=True)
    if not await wh.start_delivery(d.id):
        raise HTTPException(503, "The delivery system is unavailable right now; try again shortly.")
    return out


# ---------------------------------------------------------------------------- event log


@router.get("/workspaces/{ws_id}/events")
async def list_events(
    ws_id: uuid.UUID,
    type: str | None = None,
    after: datetime | None = None,
    limit: int = 50,
    p: Principal = Depends(current_principal),
) -> list[dict]:
    """Recent workspace events, newest first (any member). `type` accepts an exact type or a `prefix.*`."""
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        q = select(WorkspaceEvent).where(WorkspaceEvent.workspace_id == ws_id)
        if type:
            q = (
                q.where(WorkspaceEvent.type.startswith(type[:-1], autoescape=True))
                if type.endswith(".*")
                else q.where(WorkspaceEvent.type == type)
            )
        if after:
            q = q.where(WorkspaceEvent.created_at > after)
        rows = (
            await s.scalars(q.order_by(WorkspaceEvent.created_at.desc()).limit(max(1, min(limit, 200))))
        ).all()
        return [event_out(e) for e in rows]
