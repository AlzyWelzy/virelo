# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workflow automations: definitions (versioned graphs), triggers, runs, approvals and secrets.

Members of a workspace can read its automations and run history; owners, admins and members can edit, run,
cancel and approve; only owners and admins manage secrets. Everything is also enforced by row-level security.
Resources in workspaces the user is not in return 404.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sse_starlette.sse import EventSourceResponse

from virelo.api.deps import Principal, client_ip, current_principal
from virelo.api.routers.workspaces import MANAGERS, WRITERS, my_role
from virelo.automation import graph as G
from virelo.automation import schedules, service, templates
from virelo.automation.activities import secret_purpose
from virelo.automation.limits import limits
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import User, WorkspaceRole
from virelo.db.models_automation import (
    Automation,
    AutomationApproval,
    AutomationRun,
    AutomationSecret,
    AutomationStep,
    AutomationVersion,
)
from virelo.security import crypto
from virelo.security.tokens import new_token, token_hash
from virelo.services.audit import audit
from virelo.temporal_client import get_client

router = APIRouter(tags=["automations"])
log = logging.getLogger("virelo.api.automations")

ACTIVE = service.ACTIVE
MAX_GRAPH_BYTES = 512 * 1024


# ---------------------------------------------------------------------------- shapes


def _iso(d) -> str | None:
    return d.isoformat() if d else None


def problems_of(raw: dict[str, Any]) -> list[dict[str, Any]]:
    _g, problems = G.validate(raw)
    return [p.model_dump() for p in problems]


def automation_out(
    a: Automation, *, graph: dict[str, Any] | None = None, last_run: AutomationRun | None = None
) -> dict:
    out: dict[str, Any] = {
        "id": str(a.id),
        "workspace_id": str(a.workspace_id),
        "name": a.name,
        "description": a.description,
        "version": a.version,
        "enabled": a.enabled,
        "run_as": str(a.run_as) if a.run_as else None,
        "webhook": {"configured": bool(a.webhook_token_hash), "hint": a.webhook_token_hint or None},
        "schedule_error": a.schedule_error or None,
        "created_at": _iso(a.created_at),
        "updated_at": _iso(a.updated_at),
        "last_run": run_out(last_run) if last_run else None,
    }
    if graph is not None:
        out["graph"] = graph
        out["problems"] = problems_of(graph)
        g, _p = G.validate(graph)
        sched = G.schedule_nodes(g)[0][1] if g and G.schedule_nodes(g) else None
        out["triggers"] = {
            "manual": True,
            "schedule": {"cron": sched.cron, "timezone": sched.timezone} if sched else None,
            "webhook": bool(g and G.has_webhook(g)),
        }
    return out


def run_out(r: AutomationRun) -> dict:
    return {
        "id": str(r.id),
        "automation_id": str(r.automation_id),
        "workspace_id": str(r.workspace_id),
        "version": r.version,
        "status": r.status,
        "trigger": r.trigger,
        "trigger_node_id": r.trigger_node_id,
        "trigger_payload": r.trigger_payload,
        "actor_id": str(r.actor_id) if r.actor_id else None,
        "rerun_of": str(r.rerun_of) if r.rerun_of else None,
        "error": r.error or None,
        "created_at": _iso(r.created_at),
        "started_at": _iso(r.started_at),
        "finished_at": _iso(r.finished_at),
    }


def step_out(st: AutomationStep) -> dict:
    return {
        "node_id": st.node_id,
        "node_type": st.node_type,
        "status": st.status,
        "attempts": st.attempts,
        "branch": st.branch or None,
        "input": st.input,
        "output": st.output,
        "error": st.error or None,
        "started_at": _iso(st.started_at),
        "finished_at": _iso(st.finished_at),
    }


def approval_out(
    a: AutomationApproval, *, decided_by: str | None = None, automation: str | None = None
) -> dict:
    return {
        "id": str(a.id),
        "run_id": str(a.run_id),
        "automation_id": str(a.automation_id),
        "automation_name": automation,
        "workspace_id": str(a.workspace_id),
        "node_id": a.node_id,
        "status": a.status,
        "title": a.title,
        "message": a.message,
        "risk": "high" if a.high_risk else "low",
        "decided_by": decided_by,
        "decided_at": _iso(a.decided_at),
        "comment": a.comment or None,
        "expires_at": _iso(a.expires_at),
        "created_at": _iso(a.created_at),
    }


def webhook_url(token: str) -> str:
    return f"{get_settings().public_url.rstrip('/')}/api/hooks/{token}"


# ---------------------------------------------------------------------------- helpers


async def _automation(s, automation_id: uuid.UUID) -> Automation:
    a = await s.get(Automation, automation_id)
    if a is None:
        raise HTTPException(404, "Automation not found")
    return a


async def _writer(s, ws_id: uuid.UUID, p: Principal, what: str = "change automations") -> WorkspaceRole:
    role = await my_role(s, ws_id, p.user.id)
    if role not in WRITERS:
        raise HTTPException(403, f"Viewers can't {what}.")
    return role


async def _current_graph(s, a: Automation) -> dict[str, Any]:
    v = await s.scalar(
        select(AutomationVersion.graph).where(
            AutomationVersion.automation_id == a.id, AutomationVersion.version == a.version
        )
    )
    return dict(v or {"nodes": [], "edges": []})


def _check_graph_size(raw: dict[str, Any]) -> None:
    if len(json.dumps(raw, default=str)) > MAX_GRAPH_BYTES:
        raise HTTPException(413, "The workflow is too large.")
    g, problems = G.validate(raw)
    if g is None:
        raise HTTPException(
            422,
            {
                "code": "invalid_graph",
                "message": problems[0].message,
                "problems": [p.model_dump() for p in problems],
            },
        )


async def _check_outbound_urls(raw: dict[str, Any]) -> None:
    """HTTP request steps with a literal URL follow the outbound rule (security/outbound.py) when saved:
    https:// for public hosts, http:// only on the local network, never internal addresses. URLs built from
    templates are checked when the step runs. Call it after the permission check (it resolves host names)."""
    from virelo.automation.templating import is_template
    from virelo.security.outbound import OutboundRefused, OutboundUnresolvable, check_outbound_url

    for n in (raw.get("nodes") or [])[:500]:
        if not isinstance(n, dict) or n.get("type") != "http.request":
            continue
        url = str((n.get("config") or {}).get("url") or "").strip()
        if not url or is_template(url):
            continue
        try:
            await check_outbound_url(url, max_length=4000)
        except OutboundUnresolvable:
            continue  # may resolve later (or on the server's network); checked again when it runs
        except OutboundRefused as e:
            raise HTTPException(
                422,
                {
                    "code": "invalid_graph",
                    "message": f"Step {n.get('id')}: {e}",
                    "problems": [{"node_id": n.get("id"), "field": "url", "message": str(e)}],
                },
            ) from None


async def _sync(a: Automation, graph: dict[str, Any]) -> None:
    """Bring the Temporal schedule in line with the automation; remember a failure to show in the editor."""
    g, problems = G.validate(graph)
    try:
        await schedules.sync_schedule(a.id, a.enabled and not problems, g)
        error = ""
    except Exception as e:
        error = f"Could not update the schedule: {type(e).__name__}. Save again to retry."
    if error != (a.schedule_error or ""):
        async with db_session(is_admin=True) as s:
            row = await s.get(Automation, a.id)
            if row is not None:
                row.schedule_error = error
        a.schedule_error = error


# ---------------------------------------------------------------------------- catalogue


@router.get("/automation/node-types")
async def node_types(p: Principal = Depends(current_principal)) -> dict:
    from virelo.agents.specialists import SPECIALISTS
    from virelo.jobs.base import submittable_kinds

    lim = limits()
    return {
        "node_types": G.catalogue(),
        "agents": [
            {"name": "assistant", "title": "Assistant", "about": "The chat assistant with all its tools."}
        ]
        + [{"name": s.name, "title": s.title, "about": s.about} for s in SPECIALISTS],
        "job_kinds": [
            {"kind": k.name, "about": k.about, "input_schema": k.input_model.model_json_schema()}
            for k in submittable_kinds()  # only what a "Background job" step may start
            if not k.name.startswith(G.DENIED_JOB_PREFIXES)
        ],
        "limits": {
            "max_nodes": lim.max_nodes,
            "max_edges": lim.max_edges,
            "max_parallel": lim.max_parallel,
            "max_loop_items": lim.max_loop_items,
            "max_step_executions": lim.max_step_executions,
            "max_run_seconds": lim.max_run_seconds,
            "max_node_timeout_s": lim.max_node_timeout_s,
            "max_retries": lim.max_retries,
            "min_schedule_interval_minutes": lim.min_schedule_interval_minutes,
        },
    }


@router.get("/automation/templates")
async def list_templates(p: Principal = Depends(current_principal)) -> list[dict]:
    return templates.summaries()


class GraphIn(BaseModel):
    graph: dict[str, Any]


@router.post("/automation/validate")
async def validate_graph(body: GraphIn, p: Principal = Depends(current_principal)) -> dict:
    if len(json.dumps(body.graph, default=str)) > MAX_GRAPH_BYTES:
        raise HTTPException(413, "The workflow is too large.")
    problems = problems_of(body.graph)
    return {"ok": not problems, "problems": problems}


# ---------------------------------------------------------------------------- definitions


class AutomationIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    template_id: str | None = None
    graph: dict[str, Any] | None = None


class AutomationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    graph: dict[str, Any] | None = None
    note: str = Field(default="", max_length=300)


@router.get("/workspaces/{ws_id}/automations")
async def list_automations(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        autos = (
            await s.scalars(
                select(Automation)
                .where(Automation.workspace_id == ws_id)
                .order_by(Automation.updated_at.desc())
            )
        ).all()
        latest = (
            select(AutomationRun.automation_id, func.max(AutomationRun.created_at).label("at"))
            .where(AutomationRun.workspace_id == ws_id)
            .group_by(AutomationRun.automation_id)
            .subquery()
        )
        runs = (
            await s.scalars(
                select(AutomationRun).join(
                    latest,
                    (latest.c.automation_id == AutomationRun.automation_id)
                    & (latest.c.at == AutomationRun.created_at),
                )
            )
        ).all()
        by_auto = {r.automation_id: r for r in runs}
        graphs = dict(
            (
                await s.execute(
                    select(AutomationVersion.automation_id, AutomationVersion.graph)
                    .join(Automation, Automation.id == AutomationVersion.automation_id)
                    .where(Automation.workspace_id == ws_id, AutomationVersion.version == Automation.version)
                )
            ).all()
        )
    out = []
    for a in autos:
        item = automation_out(a, last_run=by_auto.get(a.id))
        g, problems = G.validate(graphs.get(a.id) or {})
        item["valid"] = not problems
        item["triggers"] = {
            "schedule": bool(g and G.schedule_nodes(g)),
            "webhook": bool(g and G.has_webhook(g)),
        }
        out.append(item)
    return out


@router.post("/workspaces/{ws_id}/automations", status_code=201)
async def create_automation(
    ws_id: uuid.UUID, body: AutomationIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    raw: dict[str, Any] = {"nodes": [], "edges": []}
    if body.template_id:
        tg = templates.template_graph(body.template_id)
        if tg is None:
            raise HTTPException(404, "Template not found")
        raw = tg
    elif body.graph is not None:
        raw = body.graph
    _check_graph_size(raw)
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
    await _check_outbound_urls(raw)
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        count = await s.scalar(
            select(func.count()).select_from(Automation).where(Automation.workspace_id == ws_id)
        )
        if count >= limits().max_automations_per_workspace:
            raise HTTPException(403, "This workspace has reached its automation limit.")
        a = Automation(
            workspace_id=ws_id,
            name=body.name.strip(),
            description=body.description.strip(),
            version=1,
            enabled=False,
            run_as=p.user.id,
            webhook_token_hint="",
            schedule_error="",
            created_by=p.user.id,
        )
        s.add(a)
        await s.flush()
        s.add(
            AutomationVersion(
                workspace_id=ws_id,
                automation_id=a.id,
                version=1,
                graph=raw,
                note=f"From template {body.template_id}" if body.template_id else "Created",
                created_by=p.user.id,
            )
        )
        await audit(
            s,
            "automation.create",
            actor=p.user.id,
            target_type="automation",
            target_id=a.id,
            workspace_id=ws_id,
            ip=client_ip(request),
            template=body.template_id,
        )
        await s.flush()
        await s.refresh(a)
    return automation_out(a, graph=raw)


@router.get("/automations/{automation_id}")
async def get_automation(automation_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        a = await _automation(s, automation_id)
        graph = await _current_graph(s, a)
        last = await s.scalar(
            select(AutomationRun)
            .where(AutomationRun.automation_id == a.id)
            .order_by(AutomationRun.created_at.desc())
            .limit(1)
        )
        run_as = await s.get(User, a.run_as) if a.run_as else None
    out = automation_out(a, graph=graph, last_run=last)
    out["run_as_email"] = run_as.email if run_as else None
    if a.enabled and out["triggers"]["schedule"]:
        out["next_runs"] = await _safe_next_runs(a.id)
    return out


async def _safe_next_runs(automation_id: uuid.UUID) -> list[str]:
    try:
        return await asyncio.wait_for(schedules.next_runs(automation_id), timeout=3)
    except Exception:
        return []


@router.put("/automations/{automation_id}")
async def update_automation(
    automation_id: uuid.UUID,
    body: AutomationUpdate,
    request: Request,
    p: Principal = Depends(current_principal),
) -> dict:
    if body.graph is not None:
        _check_graph_size(body.graph)
        async with db_session(p.user.id) as s:
            await _writer(s, (await _automation(s, automation_id)).workspace_id, p)
        await _check_outbound_urls(body.graph)
    async with db_session(p.user.id) as s:
        a = await _automation(s, automation_id)
        await _writer(s, a.workspace_id, p)
        # populate_existing: the row is already loaded; without it the lock would not refresh its values, so
        # two saves at once both wrote version n+1 (a 500) and two first enables both minted a token.
        a = await s.get(Automation, automation_id, with_for_update=True, populate_existing=True)
        graph = await _current_graph(s, a)
        if body.name is not None:
            a.name = body.name.strip()
        if body.description is not None:
            a.description = body.description.strip()
        new_version = body.graph is not None and json.dumps(body.graph, sort_keys=True) != json.dumps(
            graph, sort_keys=True
        )
        if new_version:
            a.version += 1
            graph = body.graph or {}
            s.add(
                AutomationVersion(
                    workspace_id=a.workspace_id,
                    automation_id=a.id,
                    version=a.version,
                    graph=graph,
                    note=body.note.strip(),
                    created_by=p.user.id,
                )
            )
            # Whoever changes what an automation does becomes the person its triggered runs act as.
            a.run_as = p.user.id
        a.updated_at = func.now()
        await audit(
            s,
            "automation.update",
            actor=p.user.id,
            target_type="automation",
            target_id=a.id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
            version=a.version,
        )
        await s.flush()
        await s.refresh(a)
    if new_version and a.enabled:
        await _sync(a, graph)
    return automation_out(a, graph=graph)


@router.delete("/automations/{automation_id}", status_code=204)
async def delete_automation(
    automation_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        a = await _automation(s, automation_id)
        await _writer(s, a.workspace_id, p)
        active = (
            await s.scalars(
                select(AutomationRun.workflow_id).where(
                    AutomationRun.automation_id == a.id, AutomationRun.status.in_(ACTIVE)
                )
            )
        ).all()
        enabled = a.enabled
    try:
        if enabled:
            await schedules.sync_schedule(automation_id, False, None)
        if active:
            client = await get_client()
            for wf in active:
                try:
                    await client.get_workflow_handle(wf).cancel()
                except Exception as e:  # already finished
                    log.info("could not cancel %s: %s", wf, type(e).__name__)
    except Exception as e:
        raise HTTPException(503, "The workflow engine is unavailable; try again shortly.") from e
    async with db_session(p.user.id) as s:
        a = await _automation(s, automation_id)
        await s.delete(a)
        await audit(
            s,
            "automation.delete",
            actor=p.user.id,
            target_type="automation",
            target_id=automation_id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
        )


@router.get("/automations/{automation_id}/versions")
async def list_versions(automation_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _automation(s, automation_id)
        rows = (
            await s.execute(
                select(AutomationVersion, User.email)
                .outerjoin(User, User.id == AutomationVersion.created_by)
                .where(AutomationVersion.automation_id == automation_id)
                .order_by(AutomationVersion.version.desc())
                .limit(200)
            )
        ).all()
    return [
        {"version": v.version, "note": v.note, "created_at": _iso(v.created_at), "created_by": email}
        for v, email in rows
    ]


@router.get("/automations/{automation_id}/versions/{version}")
async def get_version(
    automation_id: uuid.UUID, version: int, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _automation(s, automation_id)
        v = await s.scalar(
            select(AutomationVersion).where(
                AutomationVersion.automation_id == automation_id, AutomationVersion.version == version
            )
        )
        if v is None:
            raise HTTPException(404, "Version not found")
    return {"version": v.version, "note": v.note, "created_at": _iso(v.created_at), "graph": v.graph}


# ---------------------------------------------------------------------------- triggers


class EnabledIn(BaseModel):
    enabled: bool


@router.post("/automations/{automation_id}/enabled")
async def set_enabled(
    automation_id: uuid.UUID, body: EnabledIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    token: str | None = None
    async with db_session(p.user.id) as s:
        a = await _automation(s, automation_id)
        await _writer(s, a.workspace_id, p)
        # populate_existing: the row is already loaded; without it the lock would not refresh its values, so
        # two saves at once both wrote version n+1 (a 500) and two first enables both minted a token.
        a = await s.get(Automation, automation_id, with_for_update=True, populate_existing=True)
        graph = await _current_graph(s, a)
        g, problems = G.validate(graph)
        if body.enabled and problems:
            raise HTTPException(
                422,
                {
                    "code": "invalid_graph",
                    "message": "Fix the problems in the workflow before enabling it.",
                    "problems": [x.model_dump() for x in problems],
                },
            )
        a.enabled = body.enabled
        if body.enabled:
            a.run_as = p.user.id
            if g is not None and G.has_webhook(g) and not a.webhook_token_hash:
                token = "whk_" + new_token(32)
                a.webhook_token_hash, a.webhook_token_hint = token_hash(token), token[-4:]
        a.updated_at = func.now()
        await audit(
            s,
            "automation.enable" if body.enabled else "automation.disable",
            actor=p.user.id,
            target_type="automation",
            target_id=a.id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
        )
        await s.flush()
        await s.refresh(a)
    await _sync(a, graph)
    out = automation_out(a, graph=graph)
    if token:
        out["webhook_token"] = token
        out["webhook_url"] = webhook_url(token)
    return out


@router.post("/automations/{automation_id}/webhook-token")
async def rotate_webhook(
    automation_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Create or replace the webhook secret. The URL is shown once; only a hash is stored."""
    token = "whk_" + new_token(32)
    async with db_session(p.user.id) as s:
        a = await _automation(s, automation_id)
        await _writer(s, a.workspace_id, p)
        a.webhook_token_hash, a.webhook_token_hint = token_hash(token), token[-4:]
        a.updated_at = func.now()
        await audit(
            s,
            "automation.webhook_rotate",
            actor=p.user.id,
            target_type="automation",
            target_id=a.id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
        )
    return {"webhook_token": token, "webhook_url": webhook_url(token), "hint": token[-4:]}


@router.delete("/automations/{automation_id}/webhook-token", status_code=204)
async def revoke_webhook(
    automation_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        a = await _automation(s, automation_id)
        await _writer(s, a.workspace_id, p)
        a.webhook_token_hash, a.webhook_token_hint = None, ""
        await audit(
            s,
            "automation.webhook_revoke",
            actor=p.user.id,
            target_type="automation",
            target_id=a.id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
        )


# ---------------------------------------------------------------------------- runs


class RunIn(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    test: bool = False


@router.post("/automations/{automation_id}/runs", status_code=201)
async def start_run(
    automation_id: uuid.UUID, body: RunIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        a = await _automation(s, automation_id)
        await _writer(s, a.workspace_id, p, "run automations")
        graph = await _current_graph(s, a)
        g, problems = G.validate(graph)
        if problems or g is None:
            raise HTTPException(
                422,
                {
                    "code": "invalid_graph",
                    "message": "Fix the problems in the workflow before running it.",
                    "problems": [x.model_dump() for x in problems],
                },
            )
        trigger = "test" if body.test else "manual"
        t = G.pick_trigger(g, trigger)
        run = await service.create_run(
            s,
            a,
            trigger=trigger,
            payload=service.manual_payload(body.input),
            actor_id=p.user.id,
            created_by=p.user.id,
            trigger_node_id=t.id if t else "",
        )
        await audit(
            s,
            "automation.run",
            actor=p.user.id,
            target_type="automation_run",
            target_id=run.id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
            trigger=trigger,
        )
    await service.launch(run)
    return run_out(run)


@router.get("/automations/{automation_id}/runs")
async def list_runs(
    automation_id: uuid.UUID,
    limit: int = 50,
    status: str | None = None,
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _automation(s, automation_id)
        q = select(AutomationRun).where(AutomationRun.automation_id == automation_id)
        if status:
            q = q.where(AutomationRun.status == status)
        rows = (
            await s.scalars(q.order_by(AutomationRun.created_at.desc()).limit(max(1, min(limit, 200))))
        ).all()
    return [run_out(r) for r in rows]


async def _run_detail(s, run_id: uuid.UUID) -> dict:
    r = await s.get(AutomationRun, run_id)
    if r is None:
        raise HTTPException(404, "Run not found")
    steps = (
        await s.scalars(
            select(AutomationStep).where(AutomationStep.run_id == run_id).order_by(AutomationStep.id)
        )
    ).all()
    approvals = (
        await s.execute(
            select(AutomationApproval, User.email)
            .outerjoin(User, User.id == AutomationApproval.decided_by)
            .where(AutomationApproval.run_id == run_id)
        )
    ).all()
    graph = await s.scalar(
        select(AutomationVersion.graph).where(
            AutomationVersion.automation_id == r.automation_id, AutomationVersion.version == r.version
        )
    )
    return {
        "run": run_out(r),
        "steps": [step_out(x) for x in steps],
        "approvals": [approval_out(a, decided_by=email) for a, email in approvals],
        "graph": graph or {"nodes": [], "edges": []},
    }


@router.get("/automation-runs/{run_id}")
async def get_run(run_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return await _run_detail(s, run_id)


@router.get("/automation-runs/{run_id}/events")
async def run_events(run_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)):
    """Server-Sent Events: the run detail (without the graph) every time it changes, until the run ends."""
    async with db_session(p.user.id) as s:
        await _run_detail(s, run_id)

    async def gen():
        last = None
        while not await request.is_disconnected():
            async with db_session(p.user.id) as s:
                try:
                    detail = await _run_detail(s, run_id)
                except HTTPException:
                    return
            detail.pop("graph", None)
            blob = json.dumps(detail, sort_keys=True, default=str)
            if blob != last:
                last = blob
                yield {"data": blob}
            if detail["run"]["status"] not in ACTIVE:
                return
            await asyncio.sleep(1)

    return EventSourceResponse(gen(), ping=15)


@router.post("/automation-runs/{run_id}/cancel")
async def cancel_run(run_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        r = await s.get(AutomationRun, run_id)
        if r is None:
            raise HTTPException(404, "Run not found")
        await _writer(s, r.workspace_id, p, "cancel runs")
        if r.status not in ACTIVE:
            return run_out(r)
        wf, ws_id = r.workflow_id, r.workspace_id
        await audit(
            s,
            "automation.run_cancel",
            actor=p.user.id,
            target_type="automation_run",
            target_id=run_id,
            workspace_id=ws_id,
            ip=client_ip(request),
        )
    try:
        await (await get_client()).get_workflow_handle(wf).cancel()
    except Exception:
        # The workflow is gone (or never started): record the cancellation directly.
        async with db_session(p.user.id) as s:
            rr = await s.get(AutomationRun, run_id)
            if rr is not None and rr.status in ACTIVE:
                rr.status, rr.error, rr.finished_at = "cancelled", "Cancelled", func.now()
    return {"ok": True}


@router.post("/automation-runs/{run_id}/rerun", status_code=201)
async def rerun(run_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    """Run the same version again with the same trigger input."""
    async with db_session(p.user.id) as s:
        old = await s.get(AutomationRun, run_id)
        if old is None:
            raise HTTPException(404, "Run not found")
        await _writer(s, old.workspace_id, p, "run automations")
        a = await _automation(s, old.automation_id)
        run = await service.create_run(
            s,
            a,
            trigger="rerun",
            payload=dict(old.trigger_payload or {}),
            actor_id=p.user.id,
            created_by=p.user.id,
            trigger_node_id=old.trigger_node_id,
            version=old.version,
            rerun_of=old.id,
        )
        await audit(
            s,
            "automation.run",
            actor=p.user.id,
            target_type="automation_run",
            target_id=run.id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
            trigger="rerun",
            rerun_of=str(old.id),
        )
    await service.launch(run)
    return run_out(run)


# ---------------------------------------------------------------------------- approvals


@router.get("/workspaces/{ws_id}/automation-approvals")
async def list_approvals(
    ws_id: uuid.UUID, status: str | None = "pending", p: Principal = Depends(current_principal)
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        q = (
            select(AutomationApproval, User.email, Automation.name)
            .outerjoin(User, User.id == AutomationApproval.decided_by)
            .join(Automation, Automation.id == AutomationApproval.automation_id)
            .where(AutomationApproval.workspace_id == ws_id)
        )
        if status:
            q = q.where(AutomationApproval.status == status)
        rows = (await s.execute(q.order_by(AutomationApproval.created_at.desc()).limit(100))).all()
    return [approval_out(a, decided_by=email, automation=name) for a, email, name in rows]


class DecisionIn(BaseModel):
    approve: bool
    comment: str = Field(default="", max_length=2000)


@router.post("/automation-approvals/{approval_id}/decide")
async def decide(
    approval_id: uuid.UUID, body: DecisionIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    # Installation administrators decide high-risk requests of the workspaces they are in, also under row-level
    # security; membership is still checked below.
    async with db_session(p.user.id, is_admin=p.user.is_superadmin) as s:
        a = await s.get(AutomationApproval, approval_id)
        if a is None:
            raise HTTPException(404, "Approval not found")
        role = await _writer(s, a.workspace_id, p, "approve or reject runs")
        if a.high_risk and role not in MANAGERS and not p.user.is_superadmin:
            raise HTTPException(
                403,
                "This step leads to a high-risk action (an HTTP request to another service): only workspace "
                "owners and admins can approve or reject it.",
            )
        # Lock only after the role check (a viewer's FOR UPDATE would be filtered out by row-level security).
        a = await s.get(AutomationApproval, approval_id, with_for_update=True, populate_existing=True)
        if a is None:
            raise HTTPException(404, "Approval not found")
        if a.status != "pending":
            raise HTTPException(409, f"This request was already {a.status}.")
        if a.expires_at <= datetime.now(UTC):
            raise HTTPException(409, "This request has expired.")
        a.status = "approved" if body.approve else "rejected"
        a.decided_by, a.decided_at, a.comment = p.user.id, func.now(), body.comment.strip()
        run = await s.get(AutomationRun, a.run_id)
        wf, node_id = run.workflow_id, a.node_id
        await audit(
            s,
            "automation.approval_decide",
            actor=p.user.id,
            target_type="automation_approval",
            target_id=a.id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
            decision=a.status,
        )
        await s.flush()
        await s.refresh(a)
    try:
        from virelo.automation.workflow import AutomationRunWorkflow

        await (
            (await get_client())
            .get_workflow_handle(wf)
            .signal(AutomationRunWorkflow.approval_decided, node_id)
        )
    except Exception as e:
        # The decision is stored; the run also re-reads it when its approval timeout fires.
        log.warning("could not signal %s: %s", wf, type(e).__name__)
    return approval_out(a, decided_by=p.user.email)


# ---------------------------------------------------------------------------- secrets

SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}\Z")


HOST_PATTERN = re.compile(
    r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
)


class SecretIn(BaseModel):
    # Omit the value to change only the allowed hosts of an existing secret.
    value: str | None = Field(default=None, min_length=1, max_length=8000)
    allowed_hosts: list[str] = Field(min_length=1, max_length=20)

    @field_validator("allowed_hosts")
    @classmethod
    def _hosts(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for raw in v:
            h = raw.strip().lower().rstrip(".")
            if len(h) > 253 or not HOST_PATTERN.match(h):
                raise ValueError(f"{raw!r} is not a host name (use e.g. api.github.com or *.example.com)")
            if h not in out:
                out.append(h)
        return out


def secret_out(r: AutomationSecret) -> dict:
    return {
        "name": r.name,
        "allowed_hosts": list(r.allowed_hosts or []),
        "created_at": _iso(r.created_at),
        "updated_at": _iso(r.updated_at),
    }


@router.get("/workspaces/{ws_id}/automation-secrets")
async def list_secrets(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p, "see automation secrets")
        rows = (
            await s.scalars(
                select(AutomationSecret)
                .where(AutomationSecret.workspace_id == ws_id)
                .order_by(AutomationSecret.name)
            )
        ).all()
    return [secret_out(r) for r in rows]


@router.put("/workspaces/{ws_id}/automation-secrets/{name}")
async def put_secret(
    ws_id: uuid.UUID, name: str, body: SecretIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    if not SECRET_NAME.match(name):
        raise HTTPException(
            422, "Secret names use A-Z, 0-9 and _ and start with a letter (e.g. GITHUB_TOKEN)."
        )
    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) not in MANAGERS:
            raise HTTPException(403, "Only workspace owners and admins can manage secrets.")
        row = await s.scalar(
            select(AutomationSecret).where(
                AutomationSecret.workspace_id == ws_id, AutomationSecret.name == name
            )
        )
        enc = crypto.encrypt(body.value, secret_purpose(ws_id)) if body.value is not None else None
        if row is None and enc is None:
            raise HTTPException(422, "A new secret needs a value.")
        if row is None:
            if (
                await s.scalar(
                    select(func.count())
                    .select_from(AutomationSecret)
                    .where(AutomationSecret.workspace_id == ws_id)
                )
                >= 50
            ):
                raise HTTPException(403, "A workspace can have at most 50 automation secrets.")
            row = AutomationSecret(
                workspace_id=ws_id,
                name=name,
                value_enc=enc,
                allowed_hosts=body.allowed_hosts,
                created_by=p.user.id,
            )
            s.add(row)
        else:
            if enc is not None:
                row.value_enc = enc
            row.allowed_hosts, row.updated_at = body.allowed_hosts, func.now()
        await audit(
            s,
            "automation.secret_set",
            actor=p.user.id,
            target_type="automation_secret",
            target_id=name,
            workspace_id=ws_id,
            ip=client_ip(request),
            allowed_hosts=body.allowed_hosts,
            value_changed=enc is not None,
        )
        await s.flush()
        await s.refresh(row)
    return secret_out(row)


@router.delete("/workspaces/{ws_id}/automation-secrets/{name}", status_code=204)
async def delete_secret(
    ws_id: uuid.UUID, name: str, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) not in MANAGERS:
            raise HTTPException(403, "Only workspace owners and admins can manage secrets.")
        row = await s.scalar(
            select(AutomationSecret).where(
                AutomationSecret.workspace_id == ws_id, AutomationSecret.name == name
            )
        )
        if row is None:
            raise HTTPException(404, "Secret not found")
        await s.delete(row)
        await audit(
            s,
            "automation.secret_delete",
            actor=p.user.id,
            target_type="automation_secret",
            target_id=name,
            workspace_id=ws_id,
            ip=client_ip(request),
        )
