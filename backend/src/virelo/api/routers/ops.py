# SPDX-License-Identifier: AGPL-3.0-or-later
"""Operations API for the admin console: incidents, service status and history, recovery actions, job
admission and maintenance windows. Superadmin with MFA only; every change is audited.

The API never restarts anything itself: a restart request starts the `OpsManualRestart` workflow, whose
activity (in the worker) asks the recovery service, which enforces its own allowlist and limits.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from virelo.api.deps import Principal, client_ip, rate_limit, superadmin
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models_ops import (
    OpsAction,
    OpsComponent,
    OpsIncident,
    OpsIncidentEvent,
    OpsMaintenanceWindow,
    OpsStatusChange,
)
from virelo.ops.admission import admission_state, set_admission
from virelo.services.audit import audit
from virelo.temporal_client import get_client

router = APIRouter(prefix="/admin/ops", tags=["operations"], dependencies=[Depends(superadmin)])

SERVICE_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,59}$")
PROTECTED = frozenset({"postgres", "seaweedfs", "valkey", "temporal"})


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def incident_out(i: OpsIncident) -> dict[str, Any]:
    return {
        "id": str(i.id),
        "component": i.component,
        "category": i.category,
        "service": i.service,
        "title": i.title,
        "severity": i.severity,
        "status": i.status,
        "summary": i.summary,
        "details": i.details,
        "opened_at": _iso(i.opened_at),
        "updated_at": _iso(i.updated_at),
        "last_seen_at": _iso(i.last_seen_at),
        "resolved_at": _iso(i.resolved_at),
        "resolution": i.resolution,
        "acknowledged_at": _iso(i.acknowledged_at),
        "restart_attempts": i.restart_attempts,
        "escalated": i.escalated,
        "in_maintenance": i.in_maintenance,
        "observation_count": i.observation_count,
        "analysis": i.analysis or {},
    }


def action_out(a: OpsAction) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "at": _iso(a.at),
        "action": a.action,
        "service": a.service,
        "requested_by": a.requested_by,
        "automatic": a.requested_by == "auto",
        "incident_id": str(a.incident_id) if a.incident_id else None,
        "reason": a.reason,
        "result": a.result,
        "message": a.message,
    }


def window_out(w: OpsMaintenanceWindow, now: datetime) -> dict[str, Any]:
    return {
        "id": str(w.id),
        "starts_at": _iso(w.starts_at),
        "ends_at": _iso(w.ends_at),
        "reason": w.reason,
        "components": list(w.components or []),
        "suppress_restarts": w.suppress_restarts,
        "suppress_alerts": w.suppress_alerts,
        "active": w.starts_at <= now < w.ends_at,
    }


# ---------------------------------------------------------------------------- overview


@router.get("/summary")
async def summary() -> dict:
    now = datetime.now(UTC)
    async with db_session(is_admin=True) as s:
        open_counts = dict(
            (
                await s.execute(
                    select(OpsIncident.severity, func.count())
                    .where(OpsIncident.status == "open")
                    .group_by(OpsIncident.severity)
                )
            ).all()
        )
        comp_counts = dict(
            (await s.execute(select(OpsComponent.status, func.count()).group_by(OpsComponent.status))).all()
        )
        last_check = await s.scalar(select(func.max(OpsComponent.checked_at)))
        escalated = await s.scalar(
            select(func.count())
            .select_from(OpsIncident)
            .where(OpsIncident.status == "open", OpsIncident.escalated.is_(True))
        )
        unacked_critical = await s.scalar(
            select(func.count())
            .select_from(OpsIncident)
            .where(
                OpsIncident.status == "open",
                OpsIncident.severity == "critical",
                OpsIncident.acknowledged_at.is_(None),
            )
        )
        adm = await admission_state(s)
        active_windows = await s.scalar(
            select(func.count())
            .select_from(OpsMaintenanceWindow)
            .where(OpsMaintenanceWindow.starts_at <= now, OpsMaintenanceWindow.ends_at > now)
        )
    stale = last_check is None or now - last_check > timedelta(minutes=5)
    return {
        "open_incidents": {
            "warning": open_counts.get("warning", 0),
            "critical": open_counts.get("critical", 0),
        },
        "unacknowledged_critical": unacked_critical or 0,
        "escalated": escalated or 0,
        "components": comp_counts,
        "last_check_at": _iso(last_check),
        "monitor_stale": stale,
        "admission": adm,
        "maintenance_active": bool(active_windows),
    }


@router.get("/status")
async def status() -> list[dict]:
    async with db_session(is_admin=True) as s:
        rows = (
            await s.scalars(select(OpsComponent).order_by(OpsComponent.category, OpsComponent.component))
        ).all()
    return [
        {
            "component": r.component,
            "category": r.category,
            "status": r.status,
            "summary": r.summary,
            "value": r.value,
            "service": r.service,
            "details": r.details,
            "checked_at": _iso(r.checked_at),
            "changed_at": _iso(r.changed_at),
        }
        for r in rows
    ]


@router.get("/status/history")
async def status_history(component: str = "", days: int = 7, limit: int = 500) -> list[dict]:
    since = datetime.now(UTC) - timedelta(days=max(1, min(days, 90)))
    async with db_session(is_admin=True) as s:
        stmt = (
            select(OpsStatusChange)
            .where(OpsStatusChange.at > since)
            .order_by(OpsStatusChange.at.desc())
            .limit(max(1, min(limit, 5000)))
        )
        if component:
            stmt = stmt.where(OpsStatusChange.component == component)
        rows = (await s.scalars(stmt)).all()
    return [
        {
            "component": r.component,
            "category": r.category,
            "at": _iso(r.at),
            "old_status": r.old_status,
            "new_status": r.new_status,
            "summary": r.summary,
        }
        for r in rows
    ]


@router.post("/check-now", status_code=202)
async def check_now() -> dict:
    from virelo.ops.workflows import SCHEDULE_ID

    try:
        client = await get_client()
        await client.get_schedule_handle(SCHEDULE_ID).trigger()
    except Exception as e:
        raise HTTPException(
            503, "The workflow engine is unavailable; the monitor could not be started."
        ) from e
    return {"status": "started"}


# ---------------------------------------------------------------------------- incidents


@router.get("/incidents")
async def list_incidents(
    status: Literal["open", "resolved", "all"] = "open", severity: str = "", limit: int = 100
) -> list[dict]:
    async with db_session(is_admin=True) as s:
        stmt = select(OpsIncident).order_by(OpsIncident.opened_at.desc()).limit(max(1, min(limit, 500)))
        if status != "all":
            stmt = stmt.where(OpsIncident.status == status)
        if severity in ("warning", "critical"):
            stmt = stmt.where(OpsIncident.severity == severity)
        rows = (await s.scalars(stmt)).all()
    return [incident_out(i) for i in rows]


async def _get_incident(s, incident_id: uuid.UUID, lock: bool = False) -> OpsIncident:
    inc = await s.get(OpsIncident, incident_id, with_for_update=lock)
    if inc is None:
        raise HTTPException(404, "Incident not found")
    return inc


@router.get("/incidents/{incident_id}")
async def get_incident(incident_id: uuid.UUID) -> dict:
    async with db_session(is_admin=True) as s:
        inc = await _get_incident(s, incident_id)
        events = (
            await s.scalars(
                select(OpsIncidentEvent)
                .where(OpsIncidentEvent.incident_id == incident_id)
                .order_by(OpsIncidentEvent.id.desc())
                .limit(500)
            )
        ).all()
        actions = (
            await s.scalars(
                select(OpsAction).where(OpsAction.incident_id == incident_id).order_by(OpsAction.at.desc())
            )
        ).all()
    return {
        **incident_out(inc),
        "events": [
            {
                "id": e.id,
                "at": _iso(e.at),
                "kind": e.kind,
                "message": e.message,
                "data": e.data,
                "by_admin": e.actor_user_id is not None,
            }
            for e in events
        ],
        "actions": [action_out(a) for a in actions],
    }


@router.post("/incidents/{incident_id}/acknowledge")
async def acknowledge(incident_id: uuid.UUID, request: Request, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        inc = await _get_incident(s, incident_id, lock=True)
        if inc.status != "open":
            raise HTTPException(409, "This incident is already resolved.")
        if inc.acknowledged_at is None:
            inc.acknowledged_at, inc.acknowledged_by = datetime.now(UTC), p.user.id
            s.add(
                OpsIncidentEvent(
                    incident_id=inc.id,
                    kind="note",
                    actor_user_id=p.user.id,
                    message=f"Acknowledged by {p.user.email}.",
                )
            )
            await audit(
                s,
                "ops.incident_acknowledged",
                actor=p.user.id,
                target_type="incident",
                target_id=inc.id,
                ip=client_ip(request),
            )
        return incident_out(inc)


class ResolveIn(BaseModel):
    note: str = Field("", max_length=2000)


@router.post("/incidents/{incident_id}/resolve")
async def resolve(
    incident_id: uuid.UUID, body: ResolveIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        inc = await _get_incident(s, incident_id, lock=True)
        if inc.status != "open":
            raise HTTPException(409, "This incident is already resolved.")
        inc.status, inc.resolved_at, inc.resolution, inc.resolved_by = (
            "resolved",
            datetime.now(UTC),
            "admin",
            p.user.id,
        )
        msg = f"Resolved by {p.user.email}." + (f" Note: {body.note}" if body.note else "")
        s.add(OpsIncidentEvent(incident_id=inc.id, kind="resolved", actor_user_id=p.user.id, message=msg))
        await audit(
            s,
            "ops.incident_resolved",
            actor=p.user.id,
            target_type="incident",
            target_id=inc.id,
            ip=client_ip(request),
            resolution="admin",
        )
        return incident_out(inc)


class NoteIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@router.post("/incidents/{incident_id}/notes", status_code=201)
async def add_note(
    incident_id: uuid.UUID, body: NoteIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        inc = await _get_incident(s, incident_id)
        ev = OpsIncidentEvent(
            incident_id=inc.id,
            kind="note",
            actor_user_id=p.user.id,
            message=f"{p.user.email}: {body.message}",
        )
        s.add(ev)
        await s.flush()
        await audit(
            s,
            "ops.incident_note",
            actor=p.user.id,
            target_type="incident",
            target_id=inc.id,
            ip=client_ip(request),
        )
        return {"id": ev.id, "kind": ev.kind, "message": ev.message}


@router.post("/incidents/{incident_id}/analyze", status_code=202)
async def analyze(incident_id: uuid.UUID, request: Request, p: Principal = Depends(superadmin)) -> dict:
    from virelo.ops.settings import ops_settings
    from virelo.ops.workflows import start_analysis

    if not ops_settings().ops_agent_enabled:
        raise HTTPException(
            409, "The ops agent is turned off on this installation (VIRELO_OPS_AGENT_ENABLED)."
        )
    async with db_session(p.user.id, is_admin=True) as s:
        inc = await _get_incident(s, incident_id)
        await audit(
            s,
            "ops.analysis_requested",
            actor=p.user.id,
            target_type="incident",
            target_id=inc.id,
            ip=client_ip(request),
        )
    try:
        wid = await start_analysis(await get_client(), str(incident_id), suffix=uuid.uuid4().hex[:8])
    except Exception as e:
        raise HTTPException(503, "The workflow engine is unavailable; try again shortly.") from e
    return {"status": "started", "workflow_id": wid}


# ---------------------------------------------------------------------------- recovery actions


@router.get("/actions")
async def actions(service: str = "", limit: int = 100) -> list[dict]:
    async with db_session(is_admin=True) as s:
        stmt = select(OpsAction).order_by(OpsAction.at.desc()).limit(max(1, min(limit, 1000)))
        if service:
            stmt = stmt.where(OpsAction.service == service)
        rows = (await s.scalars(stmt)).all()
    return [action_out(a) for a in rows]


class RestartIn(BaseModel):
    service: str
    reason: str = Field("", max_length=500)
    incident_id: uuid.UUID | None = None
    # Required for databases and object storage (postgres, seaweedfs, valkey, temporal).
    allow_protected: bool = False

    @field_validator("service")
    @classmethod
    def _svc(cls, v: str) -> str:
        if not SERVICE_RE.match(v):
            raise ValueError("invalid service name")
        return v


@router.post("/restart", status_code=202)
async def restart(body: RestartIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    """Ask for a restart. Returns at once; the outcome appears in GET /actions (and the incident timeline)."""
    from virelo.ops.workflows import OpsManualRestartWorkflow
    from virelo.ops.workflows import RestartIn as WfRestartIn

    if body.service in PROTECTED and not body.allow_protected:
        raise HTTPException(
            409,
            f"'{body.service}' holds data. Restarting it interrupts every user; confirm explicitly to proceed.",
        )
    await rate_limit(f"ops-restart:{p.user.id}", 10, 300)
    if body.incident_id:
        async with db_session(is_admin=True) as s:
            await _get_incident(s, body.incident_id)
    async with db_session(p.user.id, is_admin=True) as s:
        await audit(
            s,
            "ops.restart_requested",
            actor=p.user.id,
            target_type="service",
            target_id=body.service,
            ip=client_ip(request),
            allow_protected=body.allow_protected,
            reason=body.reason,
        )
    req = WfRestartIn(
        service=body.service,
        reason=body.reason or f"manual restart by {p.user.email}",
        incident_id=str(body.incident_id) if body.incident_id else "",
        actor=str(p.user.id),
        allow_protected=body.allow_protected,
    )
    wid = f"ops-restart-{body.service}-{uuid.uuid4().hex[:8]}"
    try:
        client = await get_client()
        await client.start_workflow(
            OpsManualRestartWorkflow.run, req, id=wid, task_queue=get_settings().temporal_task_queue
        )
    except Exception as e:
        raise HTTPException(503, "The workflow engine is unavailable; try again shortly.") from e
    return {
        "status": "started",
        "service": body.service,
        "workflow_id": wid,
        "message": "Restart requested. The recovery service applies its allowlist and limits; "
        "the result appears under recent actions.",
    }


# ---------------------------------------------------------------------------- admission of new jobs


@router.get("/admission")
async def get_admission() -> dict:
    async with db_session(is_admin=True) as s:
        return await admission_state(s)


class AdmissionIn(BaseModel):
    paused: bool
    reason: str = Field("", max_length=300)


@router.put("/admission")
async def put_admission(body: AdmissionIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        value = await set_admission(
            s, paused=body.paused, source="admin", reason=body.reason or "maintenance", actor=p.user.id
        )
        await audit(
            s,
            "ops.jobs_paused" if body.paused else "ops.jobs_resumed",
            actor=p.user.id,
            target_type="system",
            target_id="admission",
            ip=client_ip(request),
            reason=body.reason,
        )
    return value


# ---------------------------------------------------------------------------- maintenance windows


@router.get("/maintenance")
async def list_maintenance(include_past: bool = False) -> list[dict]:
    now = datetime.now(UTC)
    async with db_session(is_admin=True) as s:
        stmt = select(OpsMaintenanceWindow).order_by(OpsMaintenanceWindow.starts_at.desc()).limit(200)
        if not include_past:
            stmt = stmt.where(OpsMaintenanceWindow.ends_at > now)
        rows = (await s.scalars(stmt)).all()
    return [window_out(w, now) for w in rows]


class WindowIn(BaseModel):
    starts_at: datetime
    ends_at: datetime
    reason: str = Field("", max_length=1000)
    components: list[str] = Field(default_factory=list, max_length=50)
    suppress_restarts: bool = True
    suppress_alerts: bool = True

    @field_validator("components")
    @classmethod
    def _components(cls, v: list[str]) -> list[str]:
        for c in v:
            if not re.match(r"^[a-z0-9][a-z0-9:_.-]{0,119}$", c):
                raise ValueError(f"invalid component name {c!r}")
        return v


@router.post("/maintenance", status_code=201)
async def create_maintenance(body: WindowIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    starts, ends = body.starts_at, body.ends_at
    if starts.tzinfo is None or ends.tzinfo is None:
        raise HTTPException(422, "Give times with a time zone (ISO 8601, e.g. 2026-12-05T02:00:00Z).")
    if ends <= starts:
        raise HTTPException(422, "The window must end after it starts.")
    if ends - starts > timedelta(days=7):
        raise HTTPException(422, "A maintenance window can last at most 7 days.")
    now = datetime.now(UTC)
    if ends <= now:
        raise HTTPException(422, "This window is entirely in the past.")
    async with db_session(p.user.id, is_admin=True) as s:
        w = OpsMaintenanceWindow(
            starts_at=starts,
            ends_at=ends,
            reason=body.reason,
            components=body.components,
            suppress_restarts=body.suppress_restarts,
            suppress_alerts=body.suppress_alerts,
            created_by=p.user.id,
        )
        s.add(w)
        await s.flush()
        await audit(
            s,
            "ops.maintenance_created",
            actor=p.user.id,
            target_type="maintenance",
            target_id=w.id,
            ip=client_ip(request),
            starts_at=starts.isoformat(),
            ends_at=ends.isoformat(),
            components=body.components,
        )
        return window_out(w, now)


@router.delete("/maintenance/{window_id}", status_code=204)
async def delete_maintenance(
    window_id: uuid.UUID, request: Request, p: Principal = Depends(superadmin)
) -> None:
    async with db_session(p.user.id, is_admin=True) as s:
        w = await s.get(OpsMaintenanceWindow, window_id)
        if w is None:
            raise HTTPException(404, "Maintenance window not found")
        await s.delete(w)
        await audit(
            s,
            "ops.maintenance_deleted",
            actor=p.user.id,
            target_type="maintenance",
            target_id=window_id,
            ip=client_ip(request),
        )


# ---------------------------------------------------------------------------- alert webhook (optional)


async def _webhook_out(s) -> dict:
    from virelo.ops import webhook

    cfg, secret = await webhook.load(s)
    return {
        "enabled": bool(cfg.get("enabled")),
        "format": cfg.get("format", "json"),
        "url_set": bool(secret.get("url")),
        "url_hint": cfg.get("url_hint", ""),
        "signing_secret_set": bool(secret.get("signing_secret")),
        "updated_at": cfg.get("updated_at"),
    }


@router.get("/alert-webhook")
async def get_alert_webhook() -> dict:
    """The alert webhook configuration. The URL and the signing secret are never returned."""
    async with db_session(is_admin=True) as s:
        return await _webhook_out(s)


class AlertWebhookIn(BaseModel):
    enabled: bool
    format: Literal["json", "chat"] = "json"
    # Omit (null) to keep the stored URL; required the first time.
    url: str | None = Field(None, max_length=2000)
    rotate_secret: bool = False


@router.put("/alert-webhook")
async def put_alert_webhook(
    body: AlertWebhookIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    """Configure the alert webhook. A new signing secret is returned once, when it is created or rotated."""
    from virelo.ops import webhook
    from virelo.services.settings_store import put_setting

    url = None
    if body.url is not None:
        try:
            url = await webhook.check_url(body.url)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    async with db_session(p.user.id, is_admin=True) as s:
        _cfg, secret = await webhook.load(s)
        secret = dict(secret)
        if url is not None:
            secret["url"] = url
        if body.enabled and not secret.get("url"):
            raise HTTPException(422, "Enter the webhook URL.")
        new_secret = None
        if body.rotate_secret or not secret.get("signing_secret"):
            new_secret = secret["signing_secret"] = webhook.new_secret()
        value = {
            "enabled": body.enabled,
            "format": body.format,
            "url_hint": webhook.url_hint(secret["url"]) if secret.get("url") else "",
            "updated_at": datetime.now(UTC).isoformat(),
        }
        await put_setting(s, webhook.SETTING_KEY, value, secret, actor=p.user.id)
        await audit(
            s,
            "ops.alert_webhook_updated",
            actor=p.user.id,
            target_type="setting",
            target_id=webhook.SETTING_KEY,
            ip=client_ip(request),
            enabled=body.enabled,
            format=body.format,
            url_changed=url is not None,
            secret_rotated=new_secret is not None,
        )
        await s.flush()
        out = await _webhook_out(s)
    if new_secret:
        out["signing_secret"] = new_secret  # shown once
    return out


@router.delete("/alert-webhook", status_code=204)
async def delete_alert_webhook(request: Request, p: Principal = Depends(superadmin)) -> None:
    from virelo.ops import webhook
    from virelo.services.settings_store import put_setting

    async with db_session(p.user.id, is_admin=True) as s:
        await put_setting(s, webhook.SETTING_KEY, {"enabled": False}, {}, actor=p.user.id)
        await audit(
            s,
            "ops.alert_webhook_deleted",
            actor=p.user.id,
            target_type="setting",
            target_id=webhook.SETTING_KEY,
            ip=client_ip(request),
        )


@router.post("/alert-webhook/test")
async def test_alert_webhook(request: Request, p: Principal = Depends(superadmin)) -> dict:
    """Send one test alert now (bounded to a few seconds, rate limited)."""
    from virelo.ops import webhook

    await rate_limit(f"ops-webhook-test:{p.user.id}", 5, 300)
    async with db_session(p.user.id, is_admin=True) as s:
        cfg, secret = await webhook.load(s)
        await audit(
            s,
            "ops.alert_webhook_tested",
            actor=p.user.id,
            target_type="setting",
            target_id=webhook.SETTING_KEY,
            ip=client_ip(request),
        )
    if not secret.get("url"):
        raise HTTPException(409, "Configure the webhook URL first.")
    payload = webhook.build_body(
        cfg.get("format", "json"),
        "test",
        "[Virelo] Test alert",
        f"A test alert sent by {p.user.email} from the admin console. No action needed.",
        {"id": None, "component": "test", "severity": "warning", "status": "test", "title": "Test alert"},
    )
    r = await webhook.send(str(secret["url"]), str(secret.get("signing_secret", "")), payload)
    return {"ok": r.ok, "status": r.status, "error": r.error, "ms": r.ms}
