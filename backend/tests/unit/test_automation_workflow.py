# SPDX-License-Identifier: AGPL-3.0-or-later
"""The AutomationRun workflow on a real (local, time-skipping) Temporal test server, then replayed.

The workflow code is the production code; only the activities are replaced by in-memory fakes with the same
names (the real ones need Postgres). Condition and transform nodes still go through the real executors, so
templates see earlier outputs exactly as in production. Every finished run's history is replayed with
`Replayer`, which fails on any non-determinism in the interpreter.

The Temporal test server is a binary the SDK downloads on first use; without network access (and no cached
copy) these tests are skipped, not faked.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from virelo.automation import executors, graph
from virelo.automation.activities import (
    ApprovalCloseIn,
    ApprovalOpened,
    ExecIn,
    FinishIn,
    JobCreateIn,
    NodeResult,
    Prepared,
    RunEnd,
    RunInput,
    RunPlan,
    SkipIn,
    StepUpdate,
)
from virelo.automation.workflow import AutomationRunWorkflow

QUEUE = "automation-test"

# ---------------------------------------------------------------------------- in-memory "database"


@dataclass
class FakeRun:
    graph: dict[str, Any]
    trigger_payload: dict[str, Any]
    status: str = "running"
    error: str = ""
    steps: dict[str, str] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=dict)
    approvals: dict[str, str] = field(default_factory=dict)  # node -> pending|approved|rejected|...
    executions: list[str] = field(default_factory=list)
    seconds_left: int = 24 * 3600


RUNS: dict[str, FakeRun] = {}


def _ctx(run_id: str, r: FakeRun) -> executors.RunCtx:
    return executors.RunCtx(
        run_id=uuid.UUID(run_id),
        workspace_id=uuid.uuid4(),
        workspace_name="WS",
        automation_id=uuid.uuid4(),
        automation_name="Auto",
        actor_id=uuid.uuid4(),
        actor_email="me@example.com",
        actor_name="Me",
        trigger="manual",
        trigger_payload=r.trigger_payload,
        started_at="2026-01-01T00:00:00+00:00",
        outputs=dict(r.outputs),
        statuses=dict(r.steps),
    )


@activity.defn(name="automation_begin")
async def fake_begin(inp: RunInput) -> RunPlan:
    r = RUNS[inp.run_id]
    g, problems = graph.validate(r.graph, specialists=set(), job_kinds=set())
    assert g is not None and not problems, problems
    trigger = graph.pick_trigger(g, "manual")
    assert trigger is not None
    r.steps = {n.id: "pending" for n in g.nodes}
    r.steps[trigger.id] = "succeeded"
    r.outputs[trigger.id] = r.trigger_payload
    return RunPlan(
        run_id=inp.run_id,
        graph=g.model_dump(mode="json"),
        trigger_node_id=trigger.id,
        actor_id=str(uuid.uuid4()),
        workspace_id=str(uuid.uuid4()),
        seconds_left=r.seconds_left,
    )


@activity.defn(name="automation_end")
async def fake_end(end: RunEnd) -> None:
    r = RUNS[end.run_id]
    r.status, r.error = end.status, end.error
    for k, v in r.steps.items():
        if v == "pending":
            r.steps[k] = "skipped" if end.status == "succeeded" else "cancelled"
        elif v in ("running", "waiting"):
            r.steps[k] = "cancelled"


@activity.defn(name="automation_step")
async def fake_step(u: StepUpdate) -> None:
    r = RUNS[u.run_id]
    r.steps[u.node_id] = u.status
    if u.output is not None:
        r.outputs[u.node_id] = u.output


@activity.defn(name="automation_skip")
async def fake_skip(inp: SkipIn) -> None:
    r = RUNS[inp.run_id]
    for nid in inp.node_ids:
        if r.steps.get(nid) == "pending":
            r.steps[nid] = "skipped"


@activity.defn(name="automation_execute")
async def fake_execute(inp: ExecIn) -> NodeResult:
    r = RUNS[inp.run_id]
    if r.steps.get(inp.node_id) == "succeeded":  # idempotent, like the real activity
        return NodeResult(ok=True, branch=r.branches.get(inp.node_id), executions=0)
    g = graph.Graph.model_validate(r.graph)
    node = g.node(inp.node_id)
    r.steps[node.id] = "running"
    r.executions.append(node.id)
    if node.label == "boom":
        r.steps[node.id] = "failed"
        raise ApplicationError("exploded", type="NodeError", non_retryable=True)
    rc = _ctx(inp.run_id, r)
    try:
        res = await executors.EXECUTORS[node.type](rc, node, graph.node_config(node), rc.template_ctx())
    except executors.NodeError as e:
        r.steps[node.id] = "failed"
        raise ApplicationError(e.message, type="NodeError", non_retryable=True) from None
    r.steps[node.id], r.outputs[node.id] = "succeeded", res.output
    if res.branch:
        r.branches[node.id] = res.branch
    return NodeResult(ok=True, branch=res.branch)


@activity.defn(name="automation_approval_open")
async def fake_approval_open(inp: ExecIn) -> ApprovalOpened:
    r = RUNS[inp.run_id]
    g = graph.Graph.model_validate(r.graph)
    cfg = graph.Approval.model_validate(g.node(inp.node_id).config)
    if inp.node_id in r.approvals:
        return ApprovalOpened("a", cfg.timeout_hours * 3600, r.approvals[inp.node_id] != "pending")
    r.approvals[inp.node_id] = "pending"
    r.steps[inp.node_id] = "waiting"
    return ApprovalOpened("a", cfg.timeout_hours * 3600)


@activity.defn(name="automation_approval_close")
async def fake_approval_close(c: ApprovalCloseIn) -> NodeResult:
    r = RUNS[c.run_id]
    g = graph.Graph.model_validate(r.graph)
    cfg = graph.Approval.model_validate(g.node(c.node_id).config)
    status = r.approvals[c.node_id]
    if status == "pending":
        if not c.timed_out:
            return NodeResult(ok=False, error="pending")
        status = r.approvals[c.node_id] = "expired"
    if status == "approved":
        res = NodeResult(ok=True, branch="approved")
    elif status == "rejected" or (status == "expired" and cfg.on_timeout == "reject"):
        res = NodeResult(ok=True, branch="rejected")
    else:
        res = NodeResult(ok=False, error="Nobody approved in time.")
    r.steps[c.node_id] = "succeeded" if res.ok else "failed"
    return res


async def _unused(*_a: Any) -> Any:  # pragma: no cover
    raise AssertionError("not used by these graphs")


@activity.defn(name="automation_prepare")
async def fake_prepare(inp: ExecIn) -> Prepared:
    return await _unused(inp)


@activity.defn(name="automation_finish_agent")
async def fake_finish_agent(f: FinishIn) -> NodeResult:
    return await _unused(f)


@activity.defn(name="automation_job_create")
async def fake_job_create(j: JobCreateIn) -> str:
    return await _unused(j)


@activity.defn(name="automation_finish_job")
async def fake_finish_job(f: FinishIn) -> NodeResult:
    return await _unused(f)


FAKE_ACTIVITIES = [
    fake_begin,
    fake_end,
    fake_step,
    fake_skip,
    fake_execute,
    fake_approval_open,
    fake_approval_close,
    fake_prepare,
    fake_finish_agent,
    fake_job_create,
    fake_finish_job,
]

# ---------------------------------------------------------------------------- environment


@pytest.fixture
async def env():
    try:
        e = await WorkflowEnvironment.start_time_skipping(plugins=[PydanticAIPlugin()])
    except Exception as exc:  # no network and no cached test server
        pytest.skip(f"Temporal test server unavailable: {type(exc).__name__}: {exc}")
    async with (
        e,
        Worker(e.client, task_queue=QUEUE, workflows=[AutomationRunWorkflow], activities=FAKE_ACTIVITIES),
    ):
        yield e


def n(id_: str, type_: str, label: str = "", **kw: Any) -> dict[str, Any]:
    extra = {k: kw.pop(k) for k in ("continue_on_error", "for_each", "retries") if k in kw}
    return {"id": id_, "type": type_, "label": label, "config": kw, **extra}


def e(src: str, dst: str, branch: str | None = None) -> dict[str, Any]:
    return {"id": f"{src}-{dst}-{branch}", "source": src, "target": dst, "branch": branch}


async def start(env: WorkflowEnvironment, nodes, edges, payload=None, seconds_left: int = 24 * 3600):
    run_id = str(uuid.uuid4())
    RUNS[run_id] = FakeRun(
        {"nodes": nodes, "edges": edges}, payload or {"input": {"n": 5}}, seconds_left=seconds_left
    )
    handle = await env.client.start_workflow(
        AutomationRunWorkflow.run,
        RunInput(run_id=run_id),
        id=f"automation-run-{run_id}",
        task_queue=QUEUE,
        execution_timeout=timedelta(days=9),
    )
    return run_id, handle


async def replay(handle) -> None:
    history = await handle.fetch_history()
    await Replayer(workflows=[AutomationRunWorkflow], plugins=[PydanticAIPlugin()]).replay_workflow(history)


async def wait_for(pred, timeout: float = 20.0) -> None:
    for _ in range(int(timeout / 0.05)):
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


START = n("start", "trigger.manual")

# ---------------------------------------------------------------------------- tests


async def test_condition_parallel_branches_join_and_templates(env):
    nodes = [
        START,
        n("check", "condition", expression="trigger.input.n > 3"),
        n("big", "transform", template="big {{ trigger.input.n }}"),
        n("small", "transform", template="small"),
        n("left", "transform", template="L:{{ nodes.big.output.text }}"),
        n("right", "transform", template="R:{{ nodes.big.output.text }}"),
        n("join", "transform", template="{{ nodes.left.output.text }}+{{ nodes.right.output.text }}"),
        n("each", "transform", template="{{ item }}", for_each="[1, 2, 3]"),
    ]
    edges = [
        e("start", "check"),
        e("check", "big", "true"),
        e("check", "small", "false"),
        e("big", "left"),
        e("big", "right"),
        e("left", "join"),
        e("right", "join"),
        e("start", "each"),
    ]
    run_id, handle = await start(env, nodes, edges)
    assert await handle.result() == run_id
    r = RUNS[run_id]
    assert r.status == "succeeded", r.error
    assert r.steps["small"] == "skipped" and r.steps["big"] == "succeeded"
    assert r.outputs["join"] == {"text": "L:big 5+R:big 5"}
    await replay(handle)


async def test_failure_stops_the_run_and_continue_on_error_does_not(env):
    nodes = [START, n("a", "transform", "boom", template="x"), n("b", "transform", template="after")]
    run_id, handle = await start(env, nodes, [e("start", "a"), e("a", "b")])
    await handle.result()
    r = RUNS[run_id]
    assert r.status == "failed" and "exploded" in r.error and r.steps["b"] == "cancelled"
    await replay(handle)

    nodes[1] = n("a", "transform", "boom", template="x", continue_on_error=True)
    run_id, handle = await start(env, nodes, [e("start", "a"), e("a", "b")])
    await handle.result()
    r = RUNS[run_id]
    assert r.status == "succeeded" and r.steps["a"] == "failed" and r.outputs["b"] == {"text": "after"}
    await replay(handle)


def _approval_graph(on_timeout: str = "reject"):
    nodes = [
        START,
        n("ok", "approval", title="Ship it?", timeout_hours=2, on_timeout=on_timeout),
        n("yes", "transform", template="shipped"),
        n("no", "transform", template="not shipped"),
    ]
    return nodes, [e("start", "ok"), e("ok", "yes", "approved"), e("ok", "no", "rejected")]


async def test_approval_waits_for_a_decision(env):
    run_id, handle = await start(env, *_approval_graph())
    await wait_for(lambda: RUNS[run_id].approvals.get("ok") == "pending")
    # A signal without a stored decision does not approve anything: the workflow re-reads the decision.
    await handle.signal(AutomationRunWorkflow.approval_decided, "ok")
    await asyncio.sleep(0.5)
    assert RUNS[run_id].steps["yes"] == "pending"
    RUNS[run_id].approvals["ok"] = "approved"
    await handle.signal(AutomationRunWorkflow.approval_decided, "ok")
    await handle.result()
    r = RUNS[run_id]
    assert r.status == "succeeded" and r.steps["yes"] == "succeeded" and r.steps["no"] == "skipped"
    await replay(handle)


async def test_approval_timeout_rejects_or_fails(env):
    # Time skipping: awaiting the result lets the server jump past the two-hour timeout.
    run_id, handle = await start(env, *_approval_graph("reject"))
    await handle.result()
    r = RUNS[run_id]
    assert r.approvals["ok"] == "expired" and r.steps["no"] == "succeeded" and r.steps["yes"] == "skipped"
    await replay(handle)

    run_id, handle = await start(env, *_approval_graph("fail"))
    await handle.result()
    r = RUNS[run_id]
    assert r.status == "failed" and r.steps["yes"] != "succeeded" and r.steps["no"] != "succeeded"
    await replay(handle)


async def test_delay_is_a_durable_timer(env):
    nodes = [START, n("wait", "delay", amount=3, unit="hours"), n("after", "transform", template="done")]
    run_id, handle = await start(env, nodes, [e("start", "wait"), e("wait", "after")])
    t0 = await env.get_current_time()
    await handle.result()
    assert (await env.get_current_time()) - t0 >= timedelta(hours=3)
    r = RUNS[run_id]
    assert r.outputs["wait"] == {"waited_seconds": 10800.0} and r.outputs["after"] == {"text": "done"}
    await replay(handle)


async def test_run_time_limit(env):
    # A run that would outlive its time budget (here 1 hour, waiting on a 2-day delay) is failed at the
    # deadline, and nothing after the delay runs.
    nodes = [START, n("wait", "delay", amount=2, unit="days"), n("after", "transform", template="late")]
    run_id, handle = await start(env, nodes, [e("start", "wait"), e("wait", "after")], seconds_left=3600)
    t0 = await env.get_current_time()
    await handle.result()
    r = RUNS[run_id]
    assert r.status == "failed" and "maximum run time" in r.error, r.error
    assert r.steps["after"] != "succeeded" and "after" not in r.executions
    assert (await env.get_current_time()) - t0 >= timedelta(hours=1)
    await replay(handle)


async def test_cancel_records_the_run_as_cancelled(env):
    run_id, handle = await start(env, *_approval_graph())
    await wait_for(lambda: RUNS[run_id].approvals.get("ok") == "pending")
    await handle.cancel()
    with pytest.raises(WorkflowFailureError):
        await handle.result()
    r = RUNS[run_id]
    assert r.status == "cancelled" and r.steps["ok"] == "cancelled" and "yes" not in r.executions
    await replay(handle)


async def test_node_status_query(env):
    run_id, handle = await start(env, *_approval_graph())
    await wait_for(lambda: RUNS[run_id].approvals.get("ok") == "pending")
    status = await handle.query(AutomationRunWorkflow.node_status)
    assert status["start"] == "succeeded" and status["ok"] == "running"
    RUNS[run_id].approvals["ok"] = "rejected"
    await handle.signal(AutomationRunWorkflow.approval_decided, "ok")
    await handle.result()
    await replay(handle)
