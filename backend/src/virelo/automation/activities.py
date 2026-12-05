# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal activities of the automation engine: every database read/write and every external call.

The run's data (node outputs) lives in Postgres, not in workflow history: activities load what they need
and write their results, so history stays small however much data a run moves. Bookkeeping (run and step
rows) is written in the system context; data access on behalf of the run (knowledge, members, job inputs) uses
the acting user's row-level security. Secrets are decrypted for the run's own workspace only and are readable
only by HTTP request steps, towards each secret's allowed hosts. A node that already succeeded is never
executed twice, and emails are queued in the same transaction that records the node's success, so a retry
cannot send them again.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from temporalio import activity
from temporalio.exceptions import ApplicationError

from virelo.automation import executors, graph, templating
from virelo.automation.executors import NodeError, RunCtx
from virelo.automation.limits import limits
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import (
    Asset,
    Job,
    KnowledgeCollection,
    KnowledgeDocument,
    RunStatus,
    User,
    UserStatus,
    Workspace,
    WorkspaceMember,
)
from virelo.db.models_automation import (
    Automation,
    AutomationApproval,
    AutomationRun,
    AutomationSecret,
    AutomationStep,
    AutomationVersion,
)
from virelo.security import crypto
from virelo.services import email as email_service

WRITER_ROLES = ("owner", "admin", "member")
TERMINAL = ("succeeded", "failed", "cancelled")
MAX_PROMPT_CHARS = 40_000
MAX_JOB_INPUT_CHARS = 20_000
JOB_NS = uuid.UUID("5d3f3c1e-6a43-4c55-9a5e-2b8f0c1d7e11")


def secret_purpose(workspace_id: uuid.UUID | str) -> str:
    return f"automation-secret:{workspace_id}"


# ---------------------------------------------------------------------------- dataclasses


@dataclass
class RunInput:
    run_id: str = ""
    # Set by schedules, which start the workflow before a run row exists.
    automation_id: str = ""
    trigger: str = ""
    trigger_node_id: str = ""


@dataclass
class EngineLimits:
    """Everything configurable the workflow code depends on, read once by automation_begin and so recorded
    in the run's history: changing VIRELO_AUTOMATION_* or agent settings and restarting the worker cannot
    make an in-flight run replay differently."""

    max_parallel: int = 8
    max_step_executions: int = 300
    max_loop_items: int = 25
    max_delay_seconds: int = 7 * 24 * 3600
    max_node_timeout_s: int = 3600
    max_retries: int = 5
    agent_request_limit: int = 20
    agent_max_tool_calls: int = 20
    task_queue: str = "virelo"


def engine_limits() -> EngineLimits:
    lim, s = limits(), get_settings()
    return EngineLimits(
        max_parallel=lim.max_parallel,
        max_step_executions=lim.max_step_executions,
        max_loop_items=lim.max_loop_items,
        max_delay_seconds=lim.max_delay_seconds,
        max_node_timeout_s=lim.max_node_timeout_s,
        max_retries=lim.max_retries,
        agent_request_limit=s.agent_request_limit,
        agent_max_tool_calls=s.agent_max_tool_calls,
        task_queue=s.temporal_task_queue,
    )


@dataclass
class RunPlan:
    run_id: str
    skip: bool = False
    reason: str = ""
    graph: dict[str, Any] = field(default_factory=dict)
    trigger_node_id: str = ""
    actor_id: str = ""
    workspace_id: str = ""
    seconds_left: int = 0
    limits: EngineLimits = field(default_factory=EngineLimits)


@dataclass
class ExecIn:
    run_id: str
    node_id: str
    budget: int = 1


@dataclass
class NodeResult:
    ok: bool
    branch: str | None = None
    error: str = ""
    executions: int = 1


@dataclass
class Prepared:
    done: bool = False
    items: list[Any] = field(default_factory=list)
    agent: str = ""
    looped: bool = False
    branch: str | None = None


@dataclass
class FinishIn:
    run_id: str
    node_id: str
    results: list[Any] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    looped: bool = False


@dataclass
class StepUpdate:
    run_id: str
    node_id: str
    status: str
    error: str = ""
    output: dict[str, Any] | None = None


@dataclass
class JobCreateIn:
    run_id: str
    node_id: str
    index: int
    input: dict[str, Any]


@dataclass
class ApprovalOpened:
    approval_id: str
    timeout_s: float
    already_decided: bool = False


@dataclass
class ApprovalCloseIn:
    run_id: str
    node_id: str
    timed_out: bool


@dataclass
class SkipIn:
    run_id: str
    node_ids: list[str]


@dataclass
class RunEnd:
    run_id: str
    status: str
    error: str = ""


def _fail(e: NodeError) -> ApplicationError:
    return ApplicationError(e.message, type="NodeError", non_retryable=not e.retryable)


# ---------------------------------------------------------------------------- context


async def _actor_ok(s, workspace_id: uuid.UUID, actor_id: uuid.UUID | None) -> str | None:
    if actor_id is None:
        return "Nobody is set to run this automation. Save or enable it again."
    user = await s.get(User, actor_id)
    if user is None or user.status != UserStatus.active:
        return "The account this automation runs as is no longer active."
    role = await s.scalar(
        select(WorkspaceMember.role).where(
            WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == actor_id
        )
    )
    if role is None or role.value not in WRITER_ROLES:
        return "The account this automation runs as can no longer edit this workspace."
    return None


async def load_ctx(run_id: str) -> tuple[RunCtx, graph.Graph, dict[str, AutomationStep]]:
    async with db_session(is_admin=True) as s:
        run = await s.get(AutomationRun, uuid.UUID(run_id))
        if run is None:
            raise ApplicationError("run not found", non_retryable=True)
        auto = await s.get(Automation, run.automation_id)
        ver = await s.scalar(
            select(AutomationVersion).where(
                AutomationVersion.automation_id == run.automation_id, AutomationVersion.version == run.version
            )
        )
        ws = await s.get(Workspace, run.workspace_id)
        actor = await s.get(User, run.actor_id) if run.actor_id else None
        steps = {
            st.node_id: st
            for st in (await s.scalars(select(AutomationStep).where(AutomationStep.run_id == run.id))).all()
        }
        secrets_rows = (
            await s.scalars(select(AutomationSecret).where(AutomationSecret.workspace_id == run.workspace_id))
        ).all()
        if auto is None or ver is None or ws is None or actor is None:
            raise ApplicationError("automation, version, workspace or actor is gone", non_retryable=True)
        secrets: dict[str, str] = {}
        secret_hosts = {row.name: [str(h) for h in (row.allowed_hosts or [])] for row in secrets_rows}
        for row in secrets_rows:
            try:
                secrets[row.name] = crypto.decrypt_str(row.value_enc, secret_purpose(run.workspace_id))
            except Exception:  # a secret that cannot be decrypted is simply unavailable
                activity.logger.warning("automation secret %s could not be decrypted", row.name)
        rc = RunCtx(
            run_id=run.id,
            workspace_id=run.workspace_id,
            workspace_name=ws.name,
            automation_id=auto.id,
            automation_name=auto.name,
            actor_id=actor.id,
            actor_email=actor.email,
            actor_name=actor.name,
            trigger=run.trigger,
            trigger_payload=dict(run.trigger_payload or {}),
            started_at=(run.started_at or run.created_at).isoformat(),
            outputs={k: st.output for k, st in steps.items() if st.status in ("succeeded", "failed")},
            statuses={k: st.status for k, st in steps.items()},
            secrets=secrets,
            secret_hosts=secret_hosts,
        )
        rc.emails_sent = sum(
            len(st.output.get("sent_to") or st.output.get("notified") or [])
            for st in steps.values()
            if st.status == "succeeded" and isinstance(st.output, dict)
        )
        g = graph.Graph.model_validate(ver.graph)
    return rc, g, steps


def _record(rc: RunCtx, value: Any) -> Any:
    return templating.clip(templating.redact(value, rc.secret_values))


async def _set_step(run_id: str, node_id: str, **values: Any) -> None:
    async with db_session(is_admin=True) as s:
        await s.execute(
            update(AutomationStep)
            .where(AutomationStep.run_id == uuid.UUID(run_id), AutomationStep.node_id == node_id)
            .values(**values)
        )


async def _start_emails(ids: list[str]) -> None:
    from temporalio.exceptions import WorkflowAlreadyStartedError

    from virelo.temporal_client import start_email

    for oid in ids:
        try:
            await start_email(oid)
        except WorkflowAlreadyStartedError:
            pass


# ---------------------------------------------------------------------------- run lifecycle


@activity.defn
async def automation_begin(inp: RunInput) -> RunPlan:
    lim = limits()
    wf_id = activity.info().workflow_id
    async with db_session(is_admin=True) as s:
        run = None
        if inp.run_id:
            run = await s.get(AutomationRun, uuid.UUID(inp.run_id))
        else:
            run = await s.scalar(select(AutomationRun).where(AutomationRun.workflow_id == wf_id))
        if run is None and inp.run_id:
            return RunPlan(run_id=inp.run_id, skip=True, reason="run not found")
        if run is None:
            # A schedule fired: create the run if the automation is still enabled and still has that trigger.
            auto = await s.get(Automation, uuid.UUID(inp.automation_id))
            if auto is None or not auto.enabled:
                return RunPlan(run_id="", skip=True, reason="automation deleted or disabled")
            ver = await s.scalar(
                select(AutomationVersion).where(
                    AutomationVersion.automation_id == auto.id, AutomationVersion.version == auto.version
                )
            )
            g = graph.Graph.model_validate(ver.graph if ver else {})
            if not any(n.id == inp.trigger_node_id and n.type == "trigger.schedule" for n in g.nodes):
                return RunPlan(run_id="", skip=True, reason="schedule trigger no longer in the workflow")
            active = await s.scalar(
                select(func.count())
                .select_from(AutomationRun)
                .where(
                    AutomationRun.automation_id == auto.id,
                    AutomationRun.status.in_(["queued", "running", "waiting"]),
                )
            )
            if active >= lim.max_active_runs_per_automation:
                return RunPlan(run_id="", skip=True, reason="too many active runs")
            run = AutomationRun(
                workspace_id=auto.workspace_id,
                automation_id=auto.id,
                version=auto.version,
                status="queued",
                trigger="schedule",
                trigger_node_id=inp.trigger_node_id,
                trigger_payload={"scheduled_at": datetime.now(UTC).isoformat(timespec="seconds")},
                actor_id=auto.run_as,
                workflow_id=wf_id,
                created_by=auto.run_as,
                error="",
            )
            s.add(run)
            await s.flush()
            await s.refresh(run)
        if run.status in TERMINAL:
            return RunPlan(run_id=str(run.id), skip=True, reason=f"run already {run.status}")
        ver = await s.scalar(
            select(AutomationVersion).where(
                AutomationVersion.automation_id == run.automation_id, AutomationVersion.version == run.version
            )
        )
        problem = await _actor_ok(s, run.workspace_id, run.actor_id)
        g, problems = graph.validate(ver.graph if ver else {})
        if problem is None and (g is None or problems):
            problem = "The workflow is not valid: " + "; ".join(p.message for p in problems[:3])
        trigger_id = run.trigger_node_id
        if problem is None and g is not None:
            if not trigger_id:
                t = graph.pick_trigger(g, run.trigger)
                trigger_id = t.id if t else ""
            if not any(n.id == trigger_id for n in g.nodes):
                problem = "The workflow has no trigger for this kind of run."
        if problem:
            run.status, run.error, run.finished_at = "failed", problem, func.now()
            return RunPlan(run_id=str(run.id), skip=True, reason=problem)
        assert g is not None
        run.trigger_node_id = trigger_id
        if run.status == "queued":
            run.status, run.started_at = "running", func.now()
        await s.execute(
            pg_insert(AutomationStep)
            .values(
                [
                    {
                        "workspace_id": run.workspace_id,
                        "run_id": run.id,
                        "node_id": n.id,
                        "node_type": n.type,
                        "status": "pending",
                        "attempts": 0,
                        "branch": "",
                        "input": {},
                        "output": {},
                        "error": "",
                    }
                    for n in g.nodes
                ]
            )
            .on_conflict_do_nothing(constraint="automation_steps_uniq")
        )
        payload = templating.clip(dict(run.trigger_payload or {}))
        await s.execute(
            update(AutomationStep)
            .where(AutomationStep.run_id == run.id, AutomationStep.node_id == trigger_id)
            .values(
                status="succeeded",
                attempts=1,
                output=payload,
                started_at=func.coalesce(AutomationStep.started_at, func.now()),
                finished_at=func.coalesce(AutomationStep.finished_at, func.now()),
            )
        )
        created = run.created_at or datetime.now(UTC)
        left = lim.max_run_seconds - int((datetime.now(UTC) - created).total_seconds())
        return RunPlan(
            run_id=str(run.id),
            graph=g.model_dump(mode="json"),
            trigger_node_id=trigger_id,
            actor_id=str(run.actor_id),
            workspace_id=str(run.workspace_id),
            seconds_left=max(60, left),
            limits=engine_limits(),
        )


@activity.defn
async def automation_end(end: RunEnd) -> None:
    rid = uuid.UUID(end.run_id)
    async with db_session(is_admin=True) as s:
        run = await s.get(AutomationRun, rid, with_for_update=True)
        if run is None:
            return
        if run.status not in TERMINAL:
            run.status, run.error, run.finished_at = end.status, end.error[:4000], func.now()
        leftover = "skipped" if end.status == "succeeded" else "cancelled"
        await s.execute(
            update(AutomationStep)
            .where(AutomationStep.run_id == rid, AutomationStep.status == "pending")
            .values(status=leftover)
        )
        await s.execute(
            update(AutomationStep)
            .where(AutomationStep.run_id == rid, AutomationStep.status.in_(["running", "waiting"]))
            .values(status="cancelled", finished_at=func.now())
        )
        await s.execute(
            update(AutomationApproval)
            .where(AutomationApproval.run_id == rid, AutomationApproval.status == "pending")
            .values(status="cancelled", decided_at=func.now())
        )


@activity.defn
async def automation_step(u: StepUpdate) -> None:
    values: dict[str, Any] = {"status": u.status}
    if u.status in ("running", "waiting"):
        values["started_at"] = func.coalesce(AutomationStep.started_at, func.now())
    if u.status in ("succeeded", "failed", "skipped", "cancelled"):
        values["finished_at"] = func.now()
    if u.error:
        values["error"] = u.error[:4000]
    if u.output is not None:
        values["output"] = templating.clip(u.output)
    await _set_step(u.run_id, u.node_id, **values)


@activity.defn
async def automation_skip(inp: SkipIn) -> None:
    """Record nodes the run will not execute (an untaken branch), so history and live views show it."""
    async with db_session(is_admin=True) as s:
        await s.execute(
            update(AutomationStep)
            .where(
                AutomationStep.run_id == uuid.UUID(inp.run_id),
                AutomationStep.node_id.in_(inp.node_ids),
                AutomationStep.status == "pending",
            )
            .values(status="skipped")
        )


# ---------------------------------------------------------------------------- activity-executed nodes


async def _run_executor(fn, rc: RunCtx, node: graph.NodeIn, cfg, tctx: dict) -> executors.Executed:
    try:
        return await asyncio.wait_for(fn(rc, node, cfg, tctx), timeout=graph.timeout_s(node))
    except TimeoutError:
        raise NodeError(f"Timed out after {graph.timeout_s(node)} s.", retryable=True) from None


@activity.defn
async def automation_execute(inp: ExecIn) -> NodeResult:
    attempt = activity.info().attempt
    rc, g, steps = await load_ctx(inp.run_id)
    step = steps.get(inp.node_id)
    if step is not None and step.status == "succeeded":  # retried after the result was recorded
        await _start_emails(list((step.output or {}).get("message_ids") or []))
        return NodeResult(ok=True, branch=step.branch or None, executions=0)
    node = g.node(inp.node_id)
    await _set_step(
        inp.run_id,
        inp.node_id,
        status="running",
        attempts=attempt,
        error="",
        started_at=func.coalesce(AutomationStep.started_at, func.now()),
    )
    fn = executors.EXECUTORS[node.type]
    try:
        cfg = graph.node_config(node)
        tctx = rc.template_ctx()
        items = executors.loop_items(rc, node, tctx, inp.budget)
        if items is None:
            res = await _run_executor(fn, rc, node, cfg, tctx)
            count = 1
        else:
            parts = [
                await _run_executor(fn, rc, node, cfg, rc.template_ctx(it, i)) for i, it in enumerate(items)
            ]
            res = executors.Executed(
                {"for_each": node.for_each, "items": [p.input for p in parts]},
                executors.merge_loop_outputs([p.output for p in parts]),
                None,
                [e for p in parts for e in p.emails],
            )
            count = len(items)
    except NodeError as e:
        await _set_step(inp.run_id, inp.node_id, error=templating.redact(e.message, rc.secret_values)[:4000])
        raise _fail(e) from None

    message_ids: list[str] = []
    async with db_session(is_admin=True) as s:
        row = await s.scalar(
            select(AutomationStep)
            .where(AutomationStep.run_id == rc.run_id, AutomationStep.node_id == node.id)
            .with_for_update()
        )
        if row is not None and row.status == "succeeded":
            return NodeResult(ok=True, branch=row.branch or None, executions=0)
        for m in res.emails:
            message_ids.append(str(await email_service.enqueue(s, m.to, m.subject, m.body)))
        output = _record(rc, res.output)
        if message_ids:
            output["message_ids"] = message_ids
        await s.execute(
            update(AutomationStep)
            .where(AutomationStep.run_id == rc.run_id, AutomationStep.node_id == node.id)
            .values(
                status="succeeded",
                input=_record(rc, res.input),
                output=output,
                branch=res.branch or "",
                error="",
                finished_at=func.now(),
            )
        )
    await _start_emails(message_ids)
    return NodeResult(ok=True, branch=res.branch, executions=count)


# ---------------------------------------------------------------------------- agent and job nodes


async def _check_refs(rc: RunCtx, value: Any) -> None:
    """Job inputs may only point at documents, assets and collections of the run's own workspace."""
    refs: list[tuple[type, str]] = []

    def walk(v: Any, depth: int = 0) -> None:
        if depth > 10:
            return
        if isinstance(v, dict):
            for k, x in v.items():
                key = str(k)
                if isinstance(x, str) and key.endswith(("document_id", "asset_id", "collection_id")):
                    model = (
                        KnowledgeDocument
                        if key.endswith("document_id")
                        else Asset
                        if key.endswith("asset_id")
                        else KnowledgeCollection
                    )
                    refs.append((model, x))
                walk(x, depth + 1)
        elif isinstance(v, list):
            for x in v:
                walk(x, depth + 1)

    walk(value)
    if not refs:
        return
    async with db_session(rc.actor_id) as s:
        for model, raw in refs:
            try:
                rid = uuid.UUID(raw)
            except ValueError:
                raise NodeError(f"{raw!r} is not a valid id.") from None
            row = await s.get(model, rid)
            if row is None or row.workspace_id != rc.workspace_id:
                raise NodeError(
                    f"{model.__tablename__[:-1].replace('_', ' ')} {raw} is not in this workspace."
                )


@activity.defn
async def automation_prepare(inp: ExecIn) -> Prepared:
    from virelo.jobs.base import KINDS, submittable

    rc, g, steps = await load_ctx(inp.run_id)
    step = steps.get(inp.node_id)
    if step is not None and step.status == "succeeded":
        return Prepared(done=True, branch=step.branch or None)
    node = g.node(inp.node_id)
    await _set_step(
        inp.run_id,
        inp.node_id,
        status="running",
        attempts=AutomationStep.attempts + 1,
        error="",
        started_at=func.coalesce(AutomationStep.started_at, func.now()),
    )
    try:
        cfg = graph.node_config(node)
        tctx = rc.template_ctx()
        items = executors.loop_items(rc, node, tctx, inp.budget)
        ctxs = [tctx] if items is None else [rc.template_ctx(it, i) for i, it in enumerate(items)]
        if isinstance(cfg, graph.AgentRun):
            out: list[Any] = []
            for c in ctxs:
                text = str(executors._render(cfg.prompt, c))
                if len(text) > MAX_PROMPT_CHARS:
                    text = text[:MAX_PROMPT_CHARS] + "\n[input truncated]"
                out.append(text)
            recorded = {"agent": cfg.agent, "prompt": out[0] if items is None else None, "prompts": out}
            await _set_step(inp.run_id, inp.node_id, input=_record(rc, recorded))
            return Prepared(items=out, agent=cfg.agent, looped=items is not None)
        if isinstance(cfg, graph.JobSubmit):
            kind = KINDS.get(cfg.kind)
            if kind is None or cfg.kind.startswith(graph.DENIED_JOB_PREFIXES) or not submittable(cfg.kind):
                # Also an automation saved before a kind was taken off the allowlist: the run fails here
                # (the automation itself is kept, and the editor shows the problem).
                raise NodeError(graph.job_kind_refusal(cfg.kind))
            inputs: list[Any] = []
            for c in ctxs:
                raw = executors._render(cfg.input, c)
                try:
                    validated = kind.input_model.model_validate(raw).model_dump(mode="json")
                except Exception as e:
                    raise NodeError(f"Invalid input for {cfg.kind}: {e}") from None
                if len(json.dumps(validated, default=str)) > MAX_JOB_INPUT_CHARS:
                    raise NodeError("The job input is too large.")
                await _check_refs(rc, validated)
                inputs.append(validated)
            await _set_step(inp.run_id, inp.node_id, input=_record(rc, {"kind": cfg.kind, "inputs": inputs}))
            return Prepared(items=inputs, agent=cfg.kind, looped=items is not None)
        raise NodeError(f"{node.type} cannot be prepared")
    except NodeError as e:
        await _set_step(inp.run_id, inp.node_id, error=e.message[:4000])
        raise _fail(e) from None


@activity.defn
async def automation_finish_agent(f: FinishIn) -> NodeResult:
    rc, _g, _steps = await load_ctx(f.run_id)
    outs = [{"text": str(t)} for t in f.results]
    output = executors.merge_loop_outputs(outs) if f.looped else (outs[0] if outs else {"text": ""})
    output["usage"] = f.usage
    async with db_session(is_admin=True) as s:
        row = await s.scalar(
            select(AutomationStep)
            .where(AutomationStep.run_id == rc.run_id, AutomationStep.node_id == f.node_id)
            .with_for_update()
        )
        if row is None or row.status == "succeeded":
            return NodeResult(ok=True, executions=0)
        row.status, row.output, row.error, row.finished_at = "succeeded", _record(rc, output), "", func.now()
        tokens = int(f.usage.get("input_tokens") or 0) + int(f.usage.get("output_tokens") or 0)
        if tokens:
            from virelo.services.assets import record_usage

            await record_usage(
                s,
                workspace_id=rc.workspace_id,
                user_id=rc.actor_id,
                kind="llm_tokens",
                quantity=tokens,
                unit="tokens",
                model=get_settings().llm_model,
            )
    return NodeResult(ok=True, executions=len(f.results))


@activity.defn
async def automation_job_create(j: JobCreateIn) -> str:
    """Create (once) the job row for one job.submit item. The workflow then runs it as a child workflow."""
    from fastapi import HTTPException

    from virelo.jobs.base import KINDS, submittable
    from virelo.jobs.service import admit

    job_id = uuid.uuid5(JOB_NS, f"{j.run_id}:{j.node_id}:{j.index}")
    async with db_session(is_admin=True) as s:
        if await s.get(Job, job_id) is not None:
            return str(job_id)
        run = await s.get(AutomationRun, uuid.UUID(j.run_id))
        ver = await s.scalar(
            select(AutomationVersion).where(
                AutomationVersion.automation_id == run.automation_id, AutomationVersion.version == run.version
            )
        )
        node = graph.Graph.model_validate(ver.graph).node(j.node_id)
        cfg = graph.JobSubmit.model_validate(node.config)
        user = await s.get(User, run.actor_id)
        ws_id = run.workspace_id
    if not submittable(cfg.kind):
        raise ApplicationError(graph.job_kind_refusal(cfg.kind), type="NodeError", non_retryable=True)
    kind = KINDS[cfg.kind]
    inp = kind.input_model.model_validate(j.input)
    try:
        async with db_session(user.id) as s:
            await admit(s, user, cfg.kind, inp)
            s.add(
                Job(
                    id=job_id,
                    workspace_id=ws_id,
                    created_by=user.id,
                    kind=cfg.kind,
                    status=RunStatus.queued,
                    priority=cfg.priority,
                    queue=kind.queue,
                    input=inp.model_dump(mode="json"),
                    output={},
                    progress=0.0,
                    error="",
                    usage={},
                    workflow_id=f"job-{job_id}",
                )
            )
    except HTTPException as e:
        raise ApplicationError(str(e.detail), type="NodeError", non_retryable=e.status_code != 429) from None
    return str(job_id)


@activity.defn
async def automation_finish_job(f: FinishIn) -> NodeResult:
    rc, _g, _steps = await load_ctx(f.run_id)
    ids = [uuid.UUID(str(x)) for x in f.results]
    async with db_session(is_admin=True) as s:
        jobs = {j.id: j for j in (await s.scalars(select(Job).where(Job.id.in_(ids)))).all()}
    outs, error = [], ""
    for jid in ids:
        j = jobs.get(jid)
        status = j.status.value if j else "missing"
        outs.append(
            {
                "job_id": str(jid),
                "status": status,
                "output": j.output if j else {},
                "error": j.error if j else "",
            }
        )
        if status != "succeeded" and not error:
            error = f"Job {jid} {status}" + (f": {j.error}" if j and j.error else "")
    output = executors.merge_loop_outputs(outs) if f.looped else outs[0]
    async with db_session(is_admin=True) as s:
        row = await s.scalar(
            select(AutomationStep)
            .where(AutomationStep.run_id == rc.run_id, AutomationStep.node_id == f.node_id)
            .with_for_update()
        )
        if row is not None and row.status != "succeeded":
            row.output = _record(rc, output)
            row.status = "failed" if error else "succeeded"
            row.error = error[:4000]
            row.finished_at = func.now()
    return NodeResult(ok=not error, error=error, executions=len(ids))


# ---------------------------------------------------------------------------- approvals


@activity.defn
async def automation_approval_open(inp: ExecIn) -> ApprovalOpened:
    rc, g, _steps = await load_ctx(inp.run_id)
    node = g.node(inp.node_id)
    cfg = graph.Approval.model_validate(node.config)
    timeout = min(cfg.timeout_hours * 3600, limits().max_approval_seconds)
    async with db_session(is_admin=True) as s:
        existing = await s.scalar(
            select(AutomationApproval).where(
                AutomationApproval.run_id == rc.run_id, AutomationApproval.node_id == node.id
            )
        )
        if existing is not None:
            left = (existing.expires_at - datetime.now(UTC)).total_seconds()
            return ApprovalOpened(str(existing.id), max(0.0, left), existing.status != "pending")
    tctx = rc.template_ctx()
    try:
        title = " ".join(str(executors._render(cfg.title, tctx)).split())[:300]
        message = str(executors._render(cfg.message, tctx))[:20_000]
    except NodeError as e:
        await _set_step(inp.run_id, inp.node_id, error=e.message)
        raise _fail(e) from None
    title, message = templating.redact(title, rc.secret_values), templating.redact(message, rc.secret_values)
    notify_to: list[str] = []
    if cfg.notify:
        notify_to = (await executors.workspace_writer_emails(rc.workspace_id, rc.actor_id))[:10]
    link = f"{get_settings().public_url.rstrip('/')}/w/{rc.workspace_id}/automations/{rc.automation_id}?run={rc.run_id}"
    message_ids: list[str] = []
    async with db_session(is_admin=True) as s:
        approval = AutomationApproval(
            workspace_id=rc.workspace_id,
            run_id=rc.run_id,
            automation_id=rc.automation_id,
            node_id=node.id,
            status="pending",
            title=title,
            message=message,
            high_risk=graph.approval_is_high_risk(g, node.id),
            comment="",
            expires_at=datetime.now(UTC) + timedelta(seconds=timeout),
        )
        s.add(approval)
        await s.flush()
        for to in notify_to:
            body = (
                f"The automation “{rc.automation_name}” is waiting for approval.\n\n{title}\n\n"
                f"{message}\n\nApprove or reject it here: {link}\n\nIt expires in {cfg.timeout_hours:g} hours."
            )
            message_ids.append(str(await email_service.enqueue(s, to, f"Approval needed: {title}", body)))
        await s.execute(
            update(AutomationStep)
            .where(AutomationStep.run_id == rc.run_id, AutomationStep.node_id == node.id)
            .values(
                status="waiting",
                input={
                    "title": title,
                    "message": message,
                    "timeout_hours": cfg.timeout_hours,
                    "notified": notify_to,
                },
                started_at=func.coalesce(AutomationStep.started_at, func.now()),
            )
        )
        await s.execute(
            update(AutomationRun)
            .where(AutomationRun.id == rc.run_id, AutomationRun.status == "running")
            .values(status="waiting")
        )
        approval_id = str(approval.id)
    await _start_emails(message_ids)
    return ApprovalOpened(approval_id, timeout)


@activity.defn
async def automation_approval_close(c: ApprovalCloseIn) -> NodeResult:
    rc, g, _steps = await load_ctx(c.run_id)
    cfg = graph.Approval.model_validate(g.node(c.node_id).config)
    async with db_session(is_admin=True) as s:
        a = await s.scalar(
            select(AutomationApproval)
            .where(AutomationApproval.run_id == rc.run_id, AutomationApproval.node_id == c.node_id)
            .with_for_update()
        )
        if a is None:
            raise ApplicationError("approval not found", non_retryable=True)
        if a.status == "pending":
            if not c.timed_out:
                return NodeResult(ok=False, error="pending")
            a.status, a.decided_at = "expired", func.now()
        decider = await s.get(User, a.decided_by) if a.decided_by else None
        status = a.status
        output = {
            "status": status,
            "approved": status == "approved",
            "decided_by": decider.email if decider else None,
            "comment": a.comment,
        }
        if status == "approved":
            res = NodeResult(ok=True, branch="approved")
        elif status == "rejected" or (status == "expired" and cfg.on_timeout == "reject"):
            res = NodeResult(ok=True, branch="rejected")
        else:
            res = NodeResult(
                ok=False, error="Nobody approved in time." if status == "expired" else f"Approval {status}."
            )
        await s.execute(
            update(AutomationStep)
            .where(AutomationStep.run_id == rc.run_id, AutomationStep.node_id == c.node_id)
            .values(
                status="succeeded" if res.ok else "failed",
                output=output,
                branch=res.branch or "",
                error=res.error,
                finished_at=func.now(),
            )
        )
        still_waiting = await s.scalar(
            select(func.count())
            .select_from(AutomationApproval)
            .where(AutomationApproval.run_id == rc.run_id, AutomationApproval.status == "pending")
        )
        if not still_waiting:
            await s.execute(
                update(AutomationRun)
                .where(AutomationRun.id == rc.run_id, AutomationRun.status == "waiting")
                .values(status="running")
            )
    return res


ACTIVITIES = [
    automation_begin,
    automation_end,
    automation_step,
    automation_skip,
    automation_execute,
    automation_prepare,
    automation_finish_agent,
    automation_job_create,
    automation_finish_job,
    automation_approval_open,
    automation_approval_close,
]
