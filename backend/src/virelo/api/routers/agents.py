# SPDX-License-Identifier: AGPL-3.0-or-later
"""Custom agents, versions, departments, conversation binding, tool approvals and the workforce dashboard.

Every query runs with the caller's row-level security; resources of workspaces the caller is not a member of
are reported as 404. Viewers can read but not change anything.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Date as SADate
from sqlalchemy import and_, cast, func, select
from sqlalchemy.exc import IntegrityError

from virelo.agents import registry
from virelo.agents.config import AgentConfig, check_slug, slugify
from virelo.agents.spec import DEPT_PREFIX
from virelo.api.deps import Principal, current_principal
from virelo.api.routers.workspaces import MANAGERS, WRITERS, my_role
from virelo.db import db_session, xact_lock
from virelo.db.models import Conversation, KnowledgeCollection, Run, RunStatus
from virelo.db.models_agents import (
    Agent,
    AgentInvocation,
    AgentToolApproval,
    AgentVersion,
    ConversationAgent,
    Department,
    DepartmentMember,
)
from virelo.services.audit import audit

router = APIRouter(tags=["agents"])

COLOR = r"^#[0-9a-fA-F]{6}$"


# ---------------------------------------------------------------------------- schemas


class AgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=60)
    avatar: str = Field(default="", max_length=16)
    color: str = Field(default="#5b3fe0", pattern=COLOR)
    enabled: bool = True
    delegable: bool = True
    config: AgentConfig = Field(default_factory=AgentConfig)
    note: str = Field(default="", max_length=300)


class AgentPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    avatar: str | None = Field(default=None, max_length=16)
    color: str | None = Field(default=None, pattern=COLOR)
    enabled: bool | None = None
    delegable: bool | None = None
    # Any change here is stored as a new version.
    config: AgentConfig | None = None
    note: str = Field(default="", max_length=300)


class CloneIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)


class RollbackIn(BaseModel):
    version: int = Field(ge=1)
    note: str = Field(default="", max_length=300)


class DraftIn(BaseModel):
    description: str = Field(min_length=10, max_length=4000)


class DepartmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=60)
    description: str = Field(default="", max_length=2000)
    lead_agent_id: uuid.UUID
    member_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    enabled: bool = True


class DepartmentPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    lead_agent_id: uuid.UUID | None = None
    member_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)
    enabled: bool | None = None


class BindIn(BaseModel):
    agent_id: uuid.UUID | None


class DecisionIn(BaseModel):
    decision: Literal["approve", "deny"]
    note: str = Field(default="", max_length=500)


# ---------------------------------------------------------------------------- helpers


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def agent_out(a: Agent, cfg: dict[str, Any] | None, departments: list[dict] | None = None) -> dict:
    return {
        "id": str(a.id),
        "workspace_id": str(a.workspace_id),
        "slug": a.slug,
        "name": a.name,
        "avatar": a.avatar,
        "color": a.color,
        "enabled": a.enabled,
        "delegable": a.delegable,
        "current_version": a.current_version,
        "config": cfg or {},
        "departments": departments or [],
        "created_at": _iso(a.created_at),
        "updated_at": _iso(a.updated_at),
    }


def version_out(v: AgentVersion) -> dict:
    return {
        "id": str(v.id),
        "agent_id": str(v.agent_id),
        "version": v.version,
        "config": v.config,
        "note": v.note,
        "created_by": str(v.created_by) if v.created_by else None,
        "created_at": _iso(v.created_at),
    }


def approval_out(a: AgentToolApproval) -> dict:
    return {
        "id": str(a.id),
        "run_id": str(a.run_id),
        "agent_id": str(a.agent_id) if a.agent_id else None,
        "agent_name": a.agent_name,
        "tool_call_id": a.tool_call_id,
        "tool_name": a.tool_name,
        "risk": registry.risk_of(a.tool_name),
        "high_risk": a.high_risk,
        "args": a.args,
        "status": a.status,
        "note": a.note,
        "decided_by": str(a.decided_by) if a.decided_by else None,
        "decided_at": _iso(a.decided_at),
        "created_at": _iso(a.created_at),
        "expires_at": _iso(a.expires_at),
    }


async def _writer(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in WRITERS:
        raise HTTPException(403, "Viewers can't change agents or departments.")


def waived_high_risk(cfg: dict[str, Any] | None) -> set[str]:
    """High-risk tools the agent may call without a person's approval."""
    cfg = cfg or {}
    granted = set(cfg.get("tools") or []) - set(cfg.get("approval_tools") or [])
    return {t for t in granted if registry.risk_of(t) == "high"}


async def _check_waivers(
    s, ws_id: uuid.UUID, p: Principal, new: dict[str, Any], old: dict[str, Any] | None = None
) -> None:
    """Only workspace owners and admins (and installation administrators) may let a high-risk tool run without
    approval. Waivers an owner or admin already made are kept when a member edits something else."""
    added = waived_high_risk(new) - waived_high_risk(old)
    if not added or p.user.is_superadmin or await my_role(s, ws_id, p.user.id) in MANAGERS:
        return
    raise HTTPException(
        403,
        "Only workspace owners and admins can let high-risk tools run without approval: "
        + ", ".join(sorted(added))
        + ". Keep them in approval_tools.",
    )


async def _agent(s, agent_id: uuid.UUID) -> Agent:
    a = await s.get(Agent, agent_id)
    if not a:
        raise HTTPException(404, "Agent not found")
    return a


async def _config(s, a: Agent) -> dict[str, Any]:
    cfg = await s.scalar(
        select(AgentVersion.config).where(
            AgentVersion.agent_id == a.id, AgentVersion.version == a.current_version
        )
    )
    return cfg or {}


async def _check_collections(s, ws_id: uuid.UUID, cfg: AgentConfig) -> None:
    ids = cfg.knowledge_collection_ids
    if not ids:
        return
    found = await s.scalar(
        select(func.count())
        .select_from(KnowledgeCollection)
        .where(KnowledgeCollection.workspace_id == ws_id, KnowledgeCollection.id.in_(ids))
    )
    if found != len(ids):
        raise HTTPException(422, "Some knowledge collections don't exist in this workspace.")


async def _check_model(s, ws_id: uuid.UUID, cfg: AgentConfig, current: dict[str, Any] | None = None) -> None:
    """An external model for the agent (docs/EXTERNAL_PROVIDERS.md) must be one of this workspace's models and
    usable now. Re-saving an agent whose (unchanged) model became unavailable is still allowed."""
    if cfg.model_id is None or str(cfg.model_id) == str((current or {}).get("model_id") or ""):
        return
    from virelo.byok.errors import ExternalModelUnavailable
    from virelo.byok.service import resolve_model

    try:
        await resolve_model(s, ws_id, cfg.model_id, source="agent")
    except ExternalModelUnavailable as e:
        raise HTTPException(409, f"Model: {e}") from e


def _dump(cfg: AgentConfig) -> dict[str, Any]:
    return cfg.model_dump(mode="json")


async def _unique_slug(s, model: type[Agent | Department], ws_id: uuid.UUID, base: str) -> str:
    taken = set(
        await s.scalars(
            select(model.slug).where(model.workspace_id == ws_id, model.slug.like(f"{base[:52]}%"))
        )
    )
    if base not in taken:
        return base
    for n in range(2, 1000):
        cand = f"{base[:52]}-{n}"
        if cand not in taken:
            return cand
    raise HTTPException(409, "Choose a different name.")


async def _department_links(s, ws_id: uuid.UUID) -> dict[uuid.UUID, list[dict]]:
    links: dict[uuid.UUID, list[dict]] = {}
    for d in (await s.scalars(select(Department).where(Department.workspace_id == ws_id))).all():
        links.setdefault(d.lead_agent_id, []).append({"id": str(d.id), "name": d.name, "role": "lead"})
    rows = (
        await s.execute(
            select(DepartmentMember.agent_id, Department.id, Department.name)
            .join(Department, Department.id == DepartmentMember.department_id)
            .where(DepartmentMember.workspace_id == ws_id)
        )
    ).all()
    for agent_id, dept_id, name in rows:
        links.setdefault(agent_id, []).append({"id": str(dept_id), "name": name, "role": "member"})
    return links


# ---------------------------------------------------------------------------- tool registry


@router.get("/agent-tools")
async def list_tools(p: Principal = Depends(current_principal)) -> list[dict]:
    return [t.public() for t in registry.TOOLS]


# ---------------------------------------------------------------------------- agents


@router.get("/workspaces/{ws_id}/agents")
async def list_agents(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.execute(
                select(Agent, AgentVersion.config)
                .outerjoin(
                    AgentVersion,
                    and_(AgentVersion.agent_id == Agent.id, AgentVersion.version == Agent.current_version),
                )
                .where(Agent.workspace_id == ws_id)
                .order_by(Agent.name)
            )
        ).all()
        links = await _department_links(s, ws_id)
    return [agent_out(a, cfg, links.get(a.id)) for a, cfg in rows]


@router.post("/workspaces/{ws_id}/agents", status_code=201)
async def create_agent(ws_id: uuid.UUID, body: AgentIn, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        await _check_collections(s, ws_id, body.config)
        await _check_model(s, ws_id, body.config)
        await _check_waivers(s, ws_id, p, _dump(body.config))
        if body.slug:
            if err := check_slug(body.slug):
                raise HTTPException(422, f"Handle: {err}")
            slug = body.slug
        else:
            base = slugify(body.name)
            slug = await _unique_slug(s, Agent, ws_id, base if not check_slug(base) else f"{base}-agent"[:60])
        a = Agent(
            workspace_id=ws_id,
            slug=slug,
            name=body.name.strip(),
            avatar=body.avatar.strip(),
            color=body.color,
            enabled=body.enabled,
            delegable=body.delegable,
            current_version=1,
            created_by=p.user.id,
        )
        s.add(a)
        try:
            await s.flush()
        except IntegrityError as e:
            raise HTTPException(409, f"An agent with the handle '{slug}' already exists here.") from e
        s.add(
            AgentVersion(
                workspace_id=ws_id,
                agent_id=a.id,
                version=1,
                config=_dump(body.config),
                note=body.note or "Created",
                created_by=p.user.id,
            )
        )
        await s.flush()
        await s.refresh(a)
        await audit(
            s,
            "agent.create",
            actor=p.user.id,
            target_type="agent",
            target_id=a.id,
            workspace_id=ws_id,
            tools=body.config.tools,
            approval_tools=body.config.approval_tools,
        )
        return agent_out(a, _dump(body.config))


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        a = await _agent(s, agent_id)
        links = await _department_links(s, a.workspace_id)
        return agent_out(a, await _config(s, a), links.get(a.id))


@router.patch("/agents/{agent_id}")
async def update_agent(
    agent_id: uuid.UUID, body: AgentPatch, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        a = await _agent(s, agent_id)
        await _writer(s, a.workspace_id, p)
        await _lock_agent(s, a)
        changed: list[str] = []
        for f in ("name", "avatar", "color", "enabled", "delegable"):
            v = getattr(body, f)
            if v is not None and v != getattr(a, f):
                setattr(a, f, v.strip() if isinstance(v, str) else v)
                changed.append(f)
        cfg = await _config(s, a)
        if body.config is not None:
            await _check_collections(s, a.workspace_id, body.config)
            await _check_model(s, a.workspace_id, body.config, cfg)
            new_cfg = _dump(body.config)
            await _check_waivers(s, a.workspace_id, p, new_cfg, cfg)
            if new_cfg != cfg:
                a.current_version += 1
                s.add(
                    AgentVersion(
                        workspace_id=a.workspace_id,
                        agent_id=a.id,
                        version=a.current_version,
                        config=new_cfg,
                        note=body.note,
                        created_by=p.user.id,
                    )
                )
                cfg = new_cfg
                changed.append("config")
        if changed:
            a.updated_at = func.now()
            await s.flush()
            await s.refresh(a)
            await audit(
                s,
                "agent.update",
                actor=p.user.id,
                target_type="agent",
                target_id=a.id,
                workspace_id=a.workspace_id,
                changed=changed,
                version=a.current_version,
                tools=cfg.get("tools"),
                approval_tools=cfg.get("approval_tools"),
            )
        links = await _department_links(s, a.workspace_id)
        return agent_out(a, cfg, links.get(a.id))


async def _lock_agent(s, a: Agent) -> None:
    """Lock the agent and reload it, so two saves at once write versions n+1 and n+2 instead of both n+1."""
    await s.refresh(a, with_for_update=True)


@router.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(agent_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        a = await _agent(s, agent_id)
        await _writer(s, a.workspace_id, p)
        leads = (await s.scalars(select(Department.name).where(Department.lead_agent_id == a.id))).all()
        if leads:
            raise HTTPException(
                409, f"{a.name} leads {', '.join(leads)}. Choose another lead or delete the department first."
            )
        await s.delete(a)
        await audit(
            s,
            "agent.delete",
            actor=p.user.id,
            target_type="agent",
            target_id=a.id,
            workspace_id=a.workspace_id,
        )


@router.post("/agents/{agent_id}/clone", status_code=201)
async def clone_agent(agent_id: uuid.UUID, body: CloneIn, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        src = await _agent(s, agent_id)
        await _writer(s, src.workspace_id, p)
        cfg = await _config(s, src)
        name = (body.name or f"{src.name} (copy)")[:120]
        slug = await _unique_slug(s, Agent, src.workspace_id, f"{src.slug}-copy"[:60])
        a = Agent(
            workspace_id=src.workspace_id,
            slug=slug,
            name=name,
            avatar=src.avatar,
            color=src.color,
            enabled=src.enabled,
            delegable=src.delegable,
            current_version=1,
            created_by=p.user.id,
        )
        s.add(a)
        await s.flush()
        s.add(
            AgentVersion(
                workspace_id=a.workspace_id,
                agent_id=a.id,
                version=1,
                config=cfg,
                note=f"Cloned from {src.name} v{src.current_version}"[:300],
                created_by=p.user.id,
            )
        )
        await s.flush()
        await s.refresh(a)
        await audit(
            s,
            "agent.clone",
            actor=p.user.id,
            target_type="agent",
            target_id=a.id,
            workspace_id=a.workspace_id,
            source=str(src.id),
        )
        return agent_out(a, cfg)


@router.get("/agents/{agent_id}/versions")
async def list_versions(agent_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _agent(s, agent_id)
        rows = (
            await s.scalars(
                select(AgentVersion)
                .where(AgentVersion.agent_id == agent_id)
                .order_by(AgentVersion.version.desc())
            )
        ).all()
        return [version_out(v) for v in rows]


@router.get("/agents/{agent_id}/versions/{version}")
async def get_version(agent_id: uuid.UUID, version: int, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        await _agent(s, agent_id)
        v = await s.scalar(
            select(AgentVersion).where(AgentVersion.agent_id == agent_id, AgentVersion.version == version)
        )
        if not v:
            raise HTTPException(404, "Version not found")
        return version_out(v)


@router.post("/agents/{agent_id}/rollback")
async def rollback(agent_id: uuid.UUID, body: RollbackIn, p: Principal = Depends(current_principal)) -> dict:
    """Make an old version current again. History is kept: this writes a new version with the old config."""
    async with db_session(p.user.id) as s:
        a = await _agent(s, agent_id)
        await _writer(s, a.workspace_id, p)
        await _lock_agent(s, a)
        old = await s.scalar(
            select(AgentVersion).where(
                AgentVersion.agent_id == agent_id, AgentVersion.version == body.version
            )
        )
        if not old:
            raise HTTPException(404, "Version not found")
        if body.version == a.current_version:
            raise HTTPException(409, f"Version {body.version} is already the current version.")
        # Drop tools removed from the registry since, and collections deleted since.
        try:
            cfg = AgentConfig.model_validate(
                {**old.config, "tools": registry.known(old.config.get("tools") or [])}
                | {"approval_tools": registry.known(old.config.get("approval_tools") or [])}
            )
        except ValueError as e:
            raise HTTPException(422, f"Version {body.version} can't be restored: {e}") from e
        if cfg.knowledge_collection_ids:
            existing = set(
                await s.scalars(
                    select(KnowledgeCollection.id).where(
                        KnowledgeCollection.workspace_id == a.workspace_id,
                        KnowledgeCollection.id.in_(cfg.knowledge_collection_ids),
                    )
                )
            )
            cfg.knowledge_collection_ids = [c for c in cfg.knowledge_collection_ids if c in existing]
        await _check_waivers(s, a.workspace_id, p, _dump(cfg), await _config(s, a))
        a.current_version += 1
        a.updated_at = func.now()
        s.add(
            AgentVersion(
                workspace_id=a.workspace_id,
                agent_id=a.id,
                version=a.current_version,
                config=_dump(cfg),
                note=(body.note or f"Rolled back to version {body.version}")[:300],
                created_by=p.user.id,
            )
        )
        await s.flush()
        await s.refresh(a)
        await audit(
            s,
            "agent.rollback",
            actor=p.user.id,
            target_type="agent",
            target_id=a.id,
            workspace_id=a.workspace_id,
            to_version=body.version,
            new_version=a.current_version,
        )
        links = await _department_links(s, a.workspace_id)
        return agent_out(a, _dump(cfg), links.get(a.id))


@router.post("/workspaces/{ws_id}/agents/draft", status_code=202)
async def draft_agent(ws_id: uuid.UUID, body: DraftIn, p: Principal = Depends(current_principal)) -> dict:
    """Ask the local model to draft an agent from a description. Runs as a background job; poll /api/jobs/{id}.

    The draft is only a suggestion for the builder form: nothing is saved until the user creates the agent.
    """
    from virelo.jobs.service import create_job, job_out

    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
    job = await create_job(p.user, ws_id, "agents.draft", {"description": body.description})
    return job_out(job)


# ---------------------------------------------------------------------------- departments


def dept_out(d: Department, members: list[uuid.UUID]) -> dict:
    return {
        "id": str(d.id),
        "workspace_id": str(d.workspace_id),
        "slug": d.slug,
        "key": f"{DEPT_PREFIX}{d.slug}",
        "name": d.name,
        "description": d.description,
        "lead_agent_id": str(d.lead_agent_id),
        "member_ids": [str(m) for m in members],
        "enabled": d.enabled,
        "created_at": _iso(d.created_at),
        "updated_at": _iso(d.updated_at),
    }


async def _dept(s, dept_id: uuid.UUID) -> Department:
    d = await s.get(Department, dept_id)
    if not d:
        raise HTTPException(404, "Department not found")
    return d


async def _check_agents(s, ws_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
    if not ids:
        return
    n = await s.scalar(
        select(func.count()).select_from(Agent).where(Agent.workspace_id == ws_id, Agent.id.in_(set(ids)))
    )
    if n != len(set(ids)):
        raise HTTPException(422, "Some agents don't exist in this workspace.")


async def _set_members(s, d: Department, ids: list[uuid.UUID]) -> list[uuid.UUID]:
    wanted = [i for i in dict.fromkeys(ids) if i != d.lead_agent_id]
    await _check_agents(s, d.workspace_id, wanted)
    current = {
        m.agent_id: m
        for m in (
            await s.scalars(select(DepartmentMember).where(DepartmentMember.department_id == d.id))
        ).all()
    }
    for aid, m in current.items():
        if aid not in wanted:
            await s.delete(m)
    for aid in wanted:
        if aid not in current:
            s.add(DepartmentMember(department_id=d.id, agent_id=aid, workspace_id=d.workspace_id))
    return wanted


async def _member_ids(s, dept_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        await s.scalars(
            select(DepartmentMember.agent_id)
            .where(DepartmentMember.department_id == dept_id)
            .order_by(DepartmentMember.created_at)
        )
    )


@router.get("/workspaces/{ws_id}/departments")
async def list_departments(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        depts = (
            await s.scalars(
                select(Department).where(Department.workspace_id == ws_id).order_by(Department.name)
            )
        ).all()
        members: dict[uuid.UUID, list[uuid.UUID]] = {}
        for dept_id, agent_id in (
            await s.execute(
                select(DepartmentMember.department_id, DepartmentMember.agent_id)
                .where(DepartmentMember.workspace_id == ws_id)
                .order_by(DepartmentMember.created_at)
            )
        ).all():
            members.setdefault(dept_id, []).append(agent_id)
    return [dept_out(d, members.get(d.id, [])) for d in depts]


@router.post("/workspaces/{ws_id}/departments", status_code=201)
async def create_department(
    ws_id: uuid.UUID, body: DepartmentIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        await _check_agents(s, ws_id, [body.lead_agent_id])
        if body.slug:
            if err := check_slug(body.slug):
                raise HTTPException(422, f"Handle: {err}")
            slug = body.slug
        else:
            slug = await _unique_slug(s, Department, ws_id, slugify(body.name))
        d = Department(
            workspace_id=ws_id,
            slug=slug,
            name=body.name.strip(),
            description=body.description.strip(),
            lead_agent_id=body.lead_agent_id,
            enabled=body.enabled,
            created_by=p.user.id,
        )
        s.add(d)
        try:
            await s.flush()
        except IntegrityError as e:
            raise HTTPException(409, f"A department with the handle '{slug}' already exists here.") from e
        members = await _set_members(s, d, body.member_ids)
        await s.flush()
        await s.refresh(d)
        await audit(
            s,
            "department.create",
            actor=p.user.id,
            target_type="department",
            target_id=d.id,
            workspace_id=ws_id,
        )
        return dept_out(d, members)


@router.get("/departments/{dept_id}")
async def get_department(dept_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        d = await _dept(s, dept_id)
        return dept_out(d, await _member_ids(s, d.id))


@router.patch("/departments/{dept_id}")
async def update_department(
    dept_id: uuid.UUID, body: DepartmentPatch, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        d = await _dept(s, dept_id)
        await _writer(s, d.workspace_id, p)
        if body.lead_agent_id is not None:
            await _check_agents(s, d.workspace_id, [body.lead_agent_id])
            d.lead_agent_id = body.lead_agent_id
        if body.name is not None:
            d.name = body.name.strip()
        if body.description is not None:
            d.description = body.description.strip()
        if body.enabled is not None:
            d.enabled = body.enabled
        d.updated_at = func.now()
        await s.flush()
        if body.member_ids is not None:
            members = await _set_members(s, d, body.member_ids)
        else:
            members = [m for m in await _member_ids(s, d.id) if m != d.lead_agent_id]
            await _set_members(s, d, members)  # the new lead is not also a member
        await s.flush()
        await s.refresh(d)
        await audit(
            s,
            "department.update",
            actor=p.user.id,
            target_type="department",
            target_id=d.id,
            workspace_id=d.workspace_id,
        )
        return dept_out(d, members)


@router.delete("/departments/{dept_id}", status_code=204)
async def delete_department(dept_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        d = await _dept(s, dept_id)
        await _writer(s, d.workspace_id, p)
        await s.delete(d)
        await audit(
            s,
            "department.delete",
            actor=p.user.id,
            target_type="department",
            target_id=d.id,
            workspace_id=d.workspace_id,
        )


# ---------------------------------------------------------------------------- conversation binding


async def _conversation(s, conv_id: uuid.UUID) -> Conversation:
    c = await s.get(Conversation, conv_id)
    if not c:
        raise HTTPException(404, "Conversation not found")
    return c


@router.get("/conversations/{conv_id}/agent")
async def get_binding(conv_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        await _conversation(s, conv_id)
        b = await s.get(ConversationAgent, conv_id)
        if b is None:
            return {"agent": None}
        a = await s.get(Agent, b.agent_id)
        return {"agent": agent_out(a, await _config(s, a)) if a else None}


@router.put("/conversations/{conv_id}/agent")
async def set_binding(conv_id: uuid.UUID, body: BindIn, p: Principal = Depends(current_principal)) -> dict:
    """Bind the conversation to a custom agent (its next turns run that agent), or unbind with null."""
    async with db_session(p.user.id) as s:
        c = await _conversation(s, conv_id)
        if await my_role(s, c.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't change conversations.")
        if await s.scalar(
            select(func.count())
            .select_from(Run)
            .where(Run.conversation_id == conv_id, Run.status.in_((RunStatus.queued, RunStatus.running)))
        ):
            raise HTTPException(409, "Wait for the current answer to finish before switching agents.")
        current = await s.get(ConversationAgent, conv_id)
        a = None
        if body.agent_id is not None:
            a = await s.get(Agent, body.agent_id)
            if a is None or a.workspace_id != c.workspace_id:
                raise HTTPException(404, "Agent not found in this workspace.")
        if current is not None and (a is None or current.agent_id != a.id):
            await s.delete(current)
            await s.flush()
        if a is not None and (current is None or current.agent_id != a.id):
            s.add(
                ConversationAgent(
                    conversation_id=conv_id, workspace_id=c.workspace_id, agent_id=a.id, created_by=p.user.id
                )
            )
        await audit(
            s,
            "conversation.agent_bind",
            actor=p.user.id,
            target_type="conversation",
            target_id=conv_id,
            workspace_id=c.workspace_id,
            agent_id=str(a.id) if a else None,
        )
        return {"agent": agent_out(a, await _config(s, a)) if a else None}


# ---------------------------------------------------------------------------- tool approvals


@router.get("/runs/{run_id}/approvals")
async def run_approvals(run_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        if not await s.get(Run, run_id):
            raise HTTPException(404, "Run not found")
        rows = (
            await s.scalars(
                select(AgentToolApproval)
                .where(AgentToolApproval.run_id == run_id)
                .order_by(AgentToolApproval.created_at)
            )
        ).all()
    return [approval_out(a) for a in rows]


@router.get("/workspaces/{ws_id}/approvals")
async def workspace_approvals(
    ws_id: uuid.UUID,
    status: Literal["pending", "approved", "denied", "expired"] | None = "pending",
    limit: int = Query(default=50, ge=1, le=200),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        q = select(AgentToolApproval).where(AgentToolApproval.workspace_id == ws_id)
        if status:
            q = q.where(AgentToolApproval.status == status)
        rows = (await s.scalars(q.order_by(AgentToolApproval.created_at.desc()).limit(limit))).all()
    return [approval_out(a) for a in rows]


@router.post("/approvals/{approval_id}")
async def decide(approval_id: uuid.UUID, body: DecisionIn, p: Principal = Depends(current_principal)) -> dict:
    """Approve or deny a waiting tool call. Only the person who started the answer, or a workspace owner or
    admin, may decide. When every call of the batch has a decision, the waiting run resumes."""
    from pydantic_ai.durable_exec.temporal import resolve_external_event
    from pydantic_ai.tools import DeferredToolResults, ToolDenied

    from virelo.temporal_client import get_client

    wanted = "approved" if body.decision == "approve" else "denied"
    # Installation administrators decide high-risk calls in the workspaces they are in, also under row-level
    # security; membership is still checked below.
    async with db_session(p.user.id, is_admin=p.user.is_superadmin) as s:
        a = await s.get(AgentToolApproval, approval_id)
        if not a:
            raise HTTPException(404, "Approval not found")
        role = await my_role(s, a.workspace_id, p.user.id)
        run = await s.get(Run, a.run_id)
        manager = role in MANAGERS or (role in WRITERS and p.user.is_superadmin)
        if role not in WRITERS or (not manager and (run is None or run.created_by != p.user.id)):
            raise HTTPException(
                403, "Only the person who started this answer or a workspace admin can decide."
            )
        if a.high_risk and not manager:
            raise HTTPException(
                403,
                f"'{a.tool_name}' is a high-risk tool (it can change things outside Virelo): only workspace "
                "owners and admins can approve or deny it.",
            )
        # The resume token names the workflow it resumes: it must be this run's own workflow.
        if run is None or not run.workflow_id or not a.token.startswith(f"{run.workflow_id}:"):
            raise HTTPException(409, "This request does not belong to a run that can be resumed.")
        # Serialise decisions on the whole batch. An advisory lock rather than FOR UPDATE: row-level security
        # hides the high-risk siblings of a low-risk call from a member's FOR UPDATE, and the batch must be seen
        # whole to know when every call has a decision.
        await xact_lock(s, f"agent-approval:{a.token}")
        await s.get(AgentToolApproval, approval_id, with_for_update=True, populate_existing=True)
        batch = (
            await s.scalars(
                select(AgentToolApproval)
                .where(AgentToolApproval.token == a.token)
                .order_by(AgentToolApproval.id)
                # The row is already loaded: refresh it, or a decision committed meanwhile is not seen and
                # approve and deny at once could both "win" (the run would act on one, the record the other).
                .execution_options(populate_existing=True)
            )
        ).all()
        a = next(x for x in batch if x.id == approval_id)
        now = datetime.now(UTC)
        resend = expired = False
        if a.status == "pending" and a.expires_at <= now:
            a.status, expired = "expired", True  # saved; the 409 is raised after the commit
        elif a.status != "pending":
            if a.status != wanted or any(x.status == "pending" for x in batch):
                raise HTTPException(409, f"This request was already {a.status}.")
            resend = True  # same decision again: re-deliver it in case the first delivery was lost
        else:
            a.status, a.note, a.decided_by, a.decided_at = wanted, body.note.strip(), p.user.id, now
            await audit(
                s,
                "agent.tool_approval",
                actor=p.user.id,
                target_type="run",
                target_id=a.run_id,
                workspace_id=a.workspace_id,
                tool=a.tool_name,
                decision=wanted,
                agent=a.agent_name,
            )
        complete = not expired and all(x.status != "pending" for x in batch)
        decisions: dict[str, Any] = {}
        if complete:
            for x in batch:
                if x.status == "approved":
                    decisions[x.tool_call_id] = True
                else:
                    msg = (
                        "A person denied this tool call." if x.status == "denied" else "The approval expired."
                    )
                    decisions[x.tool_call_id] = ToolDenied(f"{msg} {x.note}".strip())
        out = approval_out(a)
        token = a.token
    if expired:
        raise HTTPException(409, "This request has expired; the agent was told it was not approved.")
    if complete:
        try:
            client = await get_client()
            await resolve_external_event(client, token, DeferredToolResults(approvals=decisions))
        except Exception as e:
            if resend:
                raise HTTPException(409, "This answer is no longer waiting for a decision.") from e
            raise HTTPException(
                503, "The decision was saved but the run could not be resumed; it was probably stopped."
            ) from e
    return {**out, "resumed": complete}


# ---------------------------------------------------------------------------- workforce dashboard


@router.get("/workspaces/{ws_id}/workforce")
async def workforce(
    ws_id: uuid.UUID, days: int = Query(default=30, ge=1, le=365), p: Principal = Depends(current_principal)
) -> dict:
    since = datetime.now(UTC) - timedelta(days=days)
    inv = AgentInvocation
    ok = func.count().filter(inv.status == "succeeded")
    bad = func.count().filter(inv.status == "failed")
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.execute(
                select(
                    inv.agent_key,
                    inv.agent_id,
                    func.max(inv.agent_name),
                    func.count(),
                    ok,
                    bad,
                    func.coalesce(func.avg(inv.latency_ms).filter(inv.status == "succeeded"), 0),
                    func.coalesce(
                        func.percentile_cont(0.95)
                        .within_group(inv.latency_ms)
                        .filter(inv.status == "succeeded"),
                        0,
                    ),
                    func.coalesce(func.sum(inv.input_tokens), 0),
                    func.coalesce(func.sum(inv.output_tokens), 0),
                    func.count().filter(inv.mode != "chat"),
                    func.count().filter(inv.mode == "chat"),
                    func.max(inv.created_at),
                )
                .where(inv.workspace_id == ws_id, inv.created_at >= since)
                .group_by(inv.agent_key, inv.agent_id)
            )
        ).all()
        agents = (
            await s.scalars(select(Agent).where(Agent.workspace_id == ws_id).order_by(Agent.name))
        ).all()
        failures = (
            await s.execute(
                select(inv, Run.conversation_id)
                .outerjoin(Run, Run.id == inv.run_id)
                .where(inv.workspace_id == ws_id, inv.status == "failed", inv.created_at >= since)
                .order_by(inv.created_at.desc())
                .limit(15)
            )
        ).all()
        day = cast(inv.created_at, SADate)
        daily = (
            await s.execute(
                select(day, func.count(), func.count().filter(inv.status == "failed"))
                .where(inv.workspace_id == ws_id, inv.created_at >= since)
                .group_by(day)
                .order_by(day)
            )
        ).all()
    by_agent = {a.id: a for a in agents}
    out: list[dict] = []
    seen: set[uuid.UUID] = set()
    for key, aid, name, n, n_ok, n_bad, avg_ms, p95_ms, tin, tout, deleg, chats, last in rows:
        a = by_agent.get(aid) if aid else None
        if aid:
            seen.add(aid)
        finished = n_ok + n_bad
        out.append(
            {
                "key": a.slug if a else key,
                "agent_id": str(aid) if aid else None,
                "name": a.name if a else name or key,
                "kind": "custom" if aid else "builtin",
                "avatar": a.avatar if a else "",
                "color": a.color if a else None,
                "enabled": a.enabled if a else True,
                "runs": n,
                "succeeded": n_ok,
                "failed": n_bad,
                "success_rate": (n_ok / finished) if finished else None,
                "avg_latency_ms": round(float(avg_ms)),
                "p95_latency_ms": round(float(p95_ms)),
                "input_tokens": int(tin),
                "output_tokens": int(tout),
                "delegations": deleg,
                "chats": chats,
                "last_run_at": _iso(last),
            }
        )
    for a in agents:
        if a.id not in seen:
            out.append(
                {
                    "key": a.slug,
                    "agent_id": str(a.id),
                    "name": a.name,
                    "kind": "custom",
                    "avatar": a.avatar,
                    "color": a.color,
                    "enabled": a.enabled,
                    "runs": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "success_rate": None,
                    "avg_latency_ms": 0,
                    "p95_latency_ms": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "delegations": 0,
                    "chats": 0,
                    "last_run_at": None,
                }
            )
    out.sort(key=lambda r: (-r["runs"], r["name"].lower()))
    total = sum(r["runs"] for r in out)
    total_ok = sum(r["succeeded"] for r in out)
    total_bad = sum(r["failed"] for r in out)
    return {
        "since": since.isoformat(),
        "days": days,
        "totals": {
            "runs": total,
            "succeeded": total_ok,
            "failed": total_bad,
            "success_rate": (total_ok / (total_ok + total_bad)) if (total_ok + total_bad) else None,
            "input_tokens": sum(r["input_tokens"] for r in out),
            "output_tokens": sum(r["output_tokens"] for r in out),
            "delegations": sum(r["delegations"] for r in out),
        },
        "agents": out,
        "daily": [{"date": d.isoformat(), "runs": n, "failed": f} for d, n, f in daily],
        "recent_failures": [
            {
                "agent_key": i.agent_key,
                "agent_id": str(i.agent_id) if i.agent_id else None,
                "agent_name": i.agent_name or i.agent_key,
                "mode": i.mode,
                "error": i.error,
                "run_id": str(i.run_id) if i.run_id else None,
                "conversation_id": str(conv) if conv else None,
                "created_at": _iso(i.created_at),
            }
            for i, conv in failures
        ],
    }


@router.get("/agents/{agent_id}/invocations")
async def agent_invocations(
    agent_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _agent(s, agent_id)
        rows = (
            await s.execute(
                select(AgentInvocation, Run.conversation_id)
                .outerjoin(Run, Run.id == AgentInvocation.run_id)
                .where(AgentInvocation.agent_id == agent_id)
                .order_by(AgentInvocation.created_at.desc())
                .limit(limit)
            )
        ).all()
    return [
        {
            "id": i.id,
            "mode": i.mode,
            "status": i.status,
            "agent_version": i.agent_version,
            "latency_ms": i.latency_ms,
            "input_tokens": i.input_tokens,
            "output_tokens": i.output_tokens,
            "requests": i.requests,
            "tool_calls": i.tool_calls,
            "error": i.error,
            "run_id": str(i.run_id) if i.run_id else None,
            "conversation_id": str(conv) if conv else None,
            "created_at": _iso(i.created_at),
        }
        for i, conv in rows
    ]
