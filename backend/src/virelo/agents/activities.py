# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal activities for custom agents: loading agent specs and rosters, recording invocations and approvals.

All of them run as the user who started the run, so row-level security decides what they can see: an agent,
department or knowledge collection of another workspace simply does not exist for them.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from temporalio import activity

from virelo.agents.config import to_spec
from virelo.agents.limits import MAX_ROSTER
from virelo.agents.spec import (
    DEPT_PREFIX,
    AgentSpec,
    InvocationRecord,
    SpecRequest,
    SpecResult,
    TurnAgents,
    TurnAgentsInput,
)
from virelo.db import db_session
from virelo.db.models import Run
from virelo.db.models_agents import (
    Agent,
    AgentInvocation,
    AgentToolApproval,
    AgentVersion,
    ConversationAgent,
    Department,
    DepartmentMember,
)


async def _spec_for(s, agent: Agent, user_id: uuid.UUID, key: str | None = None) -> AgentSpec | None:
    cfg = await s.scalar(
        select(AgentVersion.config).where(
            AgentVersion.agent_id == agent.id, AgentVersion.version == agent.current_version
        )
    )
    if cfg is None:
        return None
    spec = to_spec(
        agent_id=agent.id, key=key or agent.slug, name=agent.name, version=agent.current_version, config=cfg
    )
    if cfg.get("model_id"):
        await _external_model(s, agent, str(cfg["model_id"]), spec, user_id)
    return spec


async def _external_model(s, agent: Agent, model_id: str, spec: AgentSpec, user_id: uuid.UUID) -> None:
    """Resolve the agent's external model (as the user, so only this workspace's models exist). Nothing goes to
    an external provider before the user acknowledged that once; a delegation, a department member or an
    evaluation used to reach one without it (only the chat endpoint checked)."""
    from virelo.byok.errors import ExternalModelUnavailable
    from virelo.byok.service import has_acknowledged, resolve_model

    try:
        choice = await resolve_model(s, agent.workspace_id, model_id, source="agent")
    except ExternalModelUnavailable as e:
        spec.model_error = f"{agent.name} uses an external model that is not available: {e}"
        return
    if choice.external and not await has_acknowledged(s, user_id):
        spec.model_error = (
            f"{agent.name} uses {choice.label}, an external model. The person who started this has not yet "
            "confirmed that messages may be sent to external providers (they are asked the first time they "
            "choose or send to an external model)."
        )
        return
    spec.model, spec.model_usage = choice.ref, choice.usage_label


async def _members(s, dept: Department) -> list[dict[str, str]]:
    rows = (
        await s.execute(
            select(Agent, AgentVersion.config)
            .join(DepartmentMember, DepartmentMember.agent_id == Agent.id)
            .join(
                AgentVersion,
                (AgentVersion.agent_id == Agent.id) & (AgentVersion.version == Agent.current_version),
            )
            .where(
                DepartmentMember.department_id == dept.id,
                Agent.enabled.is_(True),
                Agent.id != dept.lead_agent_id,
            )
            .order_by(Agent.name)
        )
    ).all()
    return [
        {"key": a.slug, "name": a.name, "about": str((cfg or {}).get("description") or "")[:300]}
        for a, cfg in rows
    ]


async def _lead_spec(s, dept: Department, user_id: uuid.UUID) -> SpecResult:
    lead = await s.get(Agent, dept.lead_agent_id)
    if lead is None or not lead.enabled:
        return SpecResult(error=f"The lead agent of the {dept.name} department is disabled.")
    spec = await _spec_for(s, lead, user_id, key=f"{DEPT_PREFIX}{dept.slug}")
    if spec is None:
        return SpecResult(error=f"The lead agent of the {dept.name} department has no configuration.")
    spec.members = await _members(s, dept)
    spec.department = dept.name
    return SpecResult(spec=spec)


async def load_spec(user_id: uuid.UUID, ws: uuid.UUID, key: str, purpose: str = "delegation") -> SpecResult:
    async with db_session(user_id) as s:
        if key.startswith(DEPT_PREFIX):
            dept = await s.scalar(
                select(Department).where(
                    Department.workspace_id == ws, Department.slug == key.removeprefix(DEPT_PREFIX)
                )
            )
            if dept is None:
                return SpecResult(error=f"No department {key!r} in this workspace.")
            if not dept.enabled:
                return SpecResult(error=f"The {dept.name} department is disabled.")
            return await _lead_spec(s, dept, user_id)
        agent = await s.scalar(select(Agent).where(Agent.workspace_id == ws, Agent.slug == key))
        if agent is None:
            return SpecResult(error=f"No agent {key!r} in this workspace.")
        if not agent.enabled:
            return SpecResult(error=f"The agent {agent.name} is disabled.")
        if purpose == "delegation" and not agent.delegable:
            return SpecResult(error=f"The supervisor may not delegate to {agent.name}.")
        spec = await _spec_for(s, agent, user_id)
        return SpecResult(spec=spec) if spec else SpecResult(error=f"{agent.name} has no configuration.")


@activity.defn
async def load_agent_spec(req: SpecRequest) -> SpecResult:
    return await load_spec(uuid.UUID(req.user_id), uuid.UUID(req.workspace_id), req.key, req.purpose)


async def roster(s, ws: uuid.UUID) -> list[dict[str, str]]:
    """Enabled, delegable custom agents and enabled departments, for the supervisor's delegate tool."""
    out: list[dict[str, str]] = []
    agents = (
        await s.execute(
            select(Agent, AgentVersion.config)
            .join(
                AgentVersion,
                (AgentVersion.agent_id == Agent.id) & (AgentVersion.version == Agent.current_version),
            )
            .where(Agent.workspace_id == ws, Agent.enabled.is_(True), Agent.delegable.is_(True))
            .order_by(Agent.name)
            .limit(MAX_ROSTER)
        )
    ).all()
    for a, cfg in agents:
        out.append(
            {
                "key": a.slug,
                "kind": "agent",
                "name": a.name,
                "about": str((cfg or {}).get("description") or ""),
            }
        )
    depts = (
        await s.execute(
            select(Department)
            .join(Agent, Agent.id == Department.lead_agent_id)
            .where(Department.workspace_id == ws, Department.enabled.is_(True), Agent.enabled.is_(True))
            .order_by(Department.name)
            .limit(MAX_ROSTER)
        )
    ).scalars()
    for d in depts:
        out.append(
            {"key": f"{DEPT_PREFIX}{d.slug}", "kind": "department", "name": d.name, "about": d.description}
        )
    for r in out:
        r["about"] = " ".join(r["about"].split())[:240]
    return out[:MAX_ROSTER]


@activity.defn
async def load_turn_agents(inp: TurnAgentsInput) -> TurnAgents:
    """The custom agent bound to the conversation (if any) and the delegation roster for this turn."""
    ws = uuid.UUID(inp.workspace_id)
    async with db_session(uuid.UUID(inp.user_id)) as s:
        res = TurnAgents(roster=await roster(s, ws))
        bound = await s.get(ConversationAgent, uuid.UUID(inp.conversation_id))
        if bound is None:
            return res
        agent = await s.get(Agent, bound.agent_id)
        if agent is None:
            return res
        if not agent.enabled:
            res.error = (
                f"This conversation uses the agent {agent.name}, which is disabled. Enable it or unbind it."
            )
            return res
        res.bound = await _spec_for(s, agent, uuid.UUID(inp.user_id))
        if res.bound is None:
            res.error = f"The agent {agent.name} has no configuration."
            return res
        # Talking to a department lead directly: it can assign work to its members.
        dept = await s.scalar(
            select(Department)
            .where(Department.lead_agent_id == agent.id, Department.enabled.is_(True))
            .order_by(Department.name)
            .limit(1)
        )
        if dept is not None:
            res.bound.members = await _members(s, dept)
            res.bound.department = dept.name
        return res


@activity.defn
async def record_invocation(rec: InvocationRecord) -> None:
    ws, uid = uuid.UUID(rec.workspace_id), uuid.UUID(rec.user_id)
    run_id = uuid.UUID(rec.run_id) if rec.run_id else None
    async with db_session(uid) as s:
        s.add(
            AgentInvocation(
                workspace_id=ws,
                agent_id=uuid.UUID(rec.agent_id) if rec.agent_id else None,
                agent_key=rec.agent_key[:80],
                agent_name=rec.agent_name[:120],
                agent_version=rec.agent_version,
                mode=rec.mode,
                run_id=run_id,
                created_by=uid,
                status=rec.status,
                latency_ms=max(0, rec.latency_ms),
                input_tokens=rec.input_tokens,
                output_tokens=rec.output_tokens,
                requests=rec.requests,
                tool_calls=rec.tool_calls,
                error=rec.error[:2000],
            )
        )
    if rec.end_of_turn and run_id is not None:
        # In the system context: a member's session may not change high-risk approvals (row-level security), and
        # a turn that ended must not leave any of its requests pending.
        async with db_session(is_admin=True) as s:
            await s.execute(
                update(AgentToolApproval)
                .where(
                    AgentToolApproval.run_id == run_id,
                    AgentToolApproval.workspace_id == ws,
                    AgentToolApproval.status == "pending",
                    AgentToolApproval.run_id.in_(select(Run.id).where(Run.created_by == uid)),
                )
                .values(status="expired")
            )


async def store_approval_requests(
    *,
    user_id: str,
    workspace_id: str,
    run_id: str,
    agent_id: str,
    agent_name: str,
    token: str,
    calls: list[tuple[str, str, dict[str, Any]]],
    timeout: timedelta,
) -> None:
    """Insert one pending approval per tool call. Idempotent on retry (unique on token + tool call)."""
    from virelo.agents import registry

    expires = datetime.now(UTC) + timeout
    async with db_session(uuid.UUID(user_id)) as s:
        for call_id, tool, args in calls:
            await s.execute(
                insert(AgentToolApproval)
                .values(
                    id=uuid.uuid4(),
                    workspace_id=uuid.UUID(workspace_id),
                    run_id=uuid.UUID(run_id),
                    agent_id=uuid.UUID(agent_id) if agent_id else None,
                    agent_name=agent_name[:120],
                    tool_call_id=call_id[:200],
                    tool_name=tool[:100],
                    high_risk=registry.risk_of(tool) in ("high", None),  # unknown: high
                    args=args,
                    token=token,
                    status="pending",
                    note="",
                    expires_at=expires,
                )
                .on_conflict_do_nothing(constraint="agent_tool_approvals_token_call_key")
            )


AGENT_ACTIVITIES = [load_turn_agents, load_agent_spec, record_invocation]
