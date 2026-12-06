# SPDX-License-Identifier: AGPL-3.0-or-later
"""Custom agents outside a workflow: tool gating, approvals, delegation, departments and limits.

No model server or database: FunctionModel scripts the model, and the database activities are replaced.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from pydantic_ai import UsageLimits
from pydantic_ai.external_events import resolve_external_event
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.tools import DeferredToolResults, ToolDenied
from pydantic_ai.usage import RunUsage

from virelo.agents import activities as agent_activities
from virelo.agents import custom, specialists
from virelo.agents.deps import ChatDeps
from virelo.agents.limits import MAX_ASSIGNMENTS, MAX_DELEGATIONS
from virelo.agents.spec import AgentSpec, SpecResult


def _returns(messages: list[ModelMessage]) -> list[ToolReturnPart]:
    return [p for m in messages for p in getattr(m, "parts", []) if isinstance(p, ToolReturnPart)]


def spec(key: str = "helper", **kw) -> AgentSpec:
    base = dict(id="00000000-0000-0000-0000-0000000000aa", key=key, name=key.title(), version=3)
    base.update(kw)
    return AgentSpec(**base)


def deps(**kw) -> ChatDeps:
    return ChatDeps(user_id="u", workspace_id="w", run_id="r", **kw)


# ---------------------------------------------------------------------------- deps and instructions


def test_apply_spec_and_settings():
    d = custom.apply_spec(
        deps(),
        spec(
            tools=["calculate", "http_request"],
            approval_tools=["http_request", "browse"],  # browse is not granted: dropped
            knowledge_ids=["c1"],
            temperature=0.9,
            max_tokens=10**6,
            instructions="Be terse.",
        ),
    )
    assert d.allowed_tools == ["calculate", "http_request"]
    assert d.approval_tools == ["http_request"]
    assert d.knowledge_ids == ["c1"] and d.agent_version == 3 and d.agent_key == "helper"
    ms = custom.model_settings_for(spec(temperature=0.9, max_tokens=10**6))
    assert ms["temperature"] == 0.9 and ms["max_tokens"] <= 4096
    text = custom.instructions_for(SimpleNamespace(deps=d))
    assert "Be terse." in text and "http_request" in text and "approves" in text and "untrusted" in text


def test_members_only_below_max_depth():
    lead = spec("lead", members=[{"key": "m1", "name": "M1", "about": "x"}])
    assert custom.sub_deps(deps(), lead).members  # depth 1: may assign
    assert custom.sub_deps(deps(depth=1), lead).members == []  # depth 2: never


# ---------------------------------------------------------------------------- tool gating


def visible_tools_model(seen: list[set[str]], text: str = "done") -> FunctionModel:
    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append({t.name for t in info.function_tools})
        return ModelResponse(parts=[TextPart(text)])

    return FunctionModel(fn)


async def test_only_allowed_tools_are_visible():
    seen: list[set[str]] = []
    d = custom.apply_spec(deps(), spec(tools=["calculate", "web_search"]))
    with custom.custom_sub_agent.override(model=visible_tools_model(seen)):
        await custom.custom_sub_agent.run("hi", deps=d)
    assert seen == [{"calculate", "web_search"}]

    seen.clear()
    lead = custom.apply_spec(deps(), spec(tools=[], members=[{"key": "m1", "name": "M1", "about": ""}]))
    with custom.custom_sub_agent.override(model=visible_tools_model(seen)):
        await custom.custom_sub_agent.run("hi", deps=lead)
    assert seen == [{"assign"}]  # a department lead sees only its assign tool


def calc_then_answer() -> FunctionModel:
    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        rets = _returns(messages)
        if not rets:
            return ModelResponse(parts=[ToolCallPart("calculate", {"expression": "6*7"}, tool_call_id="c1")])
        return ModelResponse(parts=[TextPart(f"result: {rets[-1].model_response_str()}")])

    return FunctionModel(fn)


@pytest.mark.parametrize("approve", [True, False])
async def test_approval_waits_for_a_decision(monkeypatch, approve):
    stored: list[dict] = []
    token_ready = asyncio.Event()

    async def fake_store(**kw):
        stored.append(kw)
        token_ready.set()

    monkeypatch.setattr(custom, "_store", fake_store)
    d = custom.apply_spec(deps(), spec(tools=["calculate"], approval_tools=["calculate"]))
    with custom.custom_sub_agent.override(model=calc_then_answer()):
        task = asyncio.create_task(custom.custom_sub_agent.run("compute", deps=d))
        await asyncio.wait_for(token_ready.wait(), 10)
        assert not task.done()  # the run is paused, waiting for a person
        (row,) = stored
        assert row["run_id"] == "r" and row["calls"] == [("c1", "calculate", {"expression": "6*7"})]
        decision = True if approve else ToolDenied("A person denied this tool call.")
        resolve_external_event(row["token"], DeferredToolResults(approvals={"c1": decision}))
        result = await asyncio.wait_for(task, 10)
    if approve:
        assert "6*7 = 42" in result.output
    else:
        assert "denied" in result.output and "42" not in result.output


async def test_tool_not_requiring_approval_runs_directly(monkeypatch):
    async def boom(**kw):
        raise AssertionError("no approval expected")

    monkeypatch.setattr(custom, "_store", boom)
    d = custom.apply_spec(deps(), spec(tools=["calculate"], approval_tools=[]))
    with custom.custom_sub_agent.override(model=calc_then_answer()):
        result = await custom.custom_sub_agent.run("compute", deps=d)
    assert "42" in result.output


async def test_approval_without_a_run_is_denied(monkeypatch):
    monkeypatch.setattr(custom, "_store", None)  # must not be called
    d = custom.apply_spec(
        ChatDeps(user_id="u", workspace_id="w"), spec(tools=["calculate"], approval_tools=["calculate"])
    )
    with custom.custom_sub_agent.override(model=calc_then_answer()):
        result = await custom.custom_sub_agent.run("compute", deps=d)
    assert "No one can approve" in result.output


# ---------------------------------------------------------------------------- delegation and departments


@pytest.fixture
def fake_db(monkeypatch):
    """Replace the database activities: specs come from a dict, invocations are collected."""
    specs: dict[str, AgentSpec] = {}
    records: list = []

    async def load_agent_spec(req):
        if req.key not in specs:
            return SpecResult(error=f"No agent {req.key!r} in this workspace.")
        return SpecResult(spec=specs[req.key])

    async def record_invocation(rec):
        records.append(rec)

    monkeypatch.setattr(agent_activities, "load_agent_spec", load_agent_spec)
    monkeypatch.setattr(agent_activities, "record_invocation", record_invocation)
    return SimpleNamespace(specs=specs, records=records)


def ctx(**kw):
    return SimpleNamespace(deps=deps(**kw), usage=RunUsage())


def lead_and_member_model() -> FunctionModel:
    """A lead assigns to its member once; a member (no assign tool) answers directly."""

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tools = {t.name for t in info.function_tools}
        rets = _returns(messages)
        if "assign" in tools and not rets:
            return ModelResponse(
                parts=[ToolCallPart("assign", {"member": "drafter", "task": "write it"}, tool_call_id="a1")]
            )
        if rets:
            return ModelResponse(parts=[TextPart(f"lead summary <{rets[-1].model_response_str()}>")])
        return ModelResponse(parts=[TextPart("member wrote it")])

    return FunctionModel(fn)


async def test_delegate_to_custom_agent(fake_db):
    fake_db.specs["helper"] = spec("helper", tools=["calculate"])
    c = ctx(roster=[{"key": "helper", "kind": "agent", "name": "Helper", "about": "helps"}])
    with custom.custom_sub_agent.override(model=visible_tools_model([], "helped")):
        out = await specialists._delegate(c, "helper", "do it")
    assert out.startswith("[Helper]") and "helped" in out
    assert c.deps.delegations == 1 and c.deps.sub_requests == 1
    (rec,) = fake_db.records
    assert (rec.agent_key, rec.mode, rec.status, rec.agent_version) == (
        "helper",
        "delegation",
        "succeeded",
        3,
    )


async def test_delegate_to_department(fake_db):
    fake_db.specs["dept:docs"] = spec(
        "dept:docs",
        name="Lead",
        department="Docs",
        members=[{"key": "drafter", "name": "Drafter", "about": ""}],
    )
    fake_db.specs["drafter"] = spec("drafter", name="Drafter")
    c = ctx(roster=[{"key": "dept:docs", "kind": "department", "name": "Docs", "about": ""}])
    with custom.custom_sub_agent.override(model=lead_and_member_model()):
        out = await specialists._delegate(c, "dept:docs", "write the docs")
    assert "Lead (Docs department)" in out and "member wrote it" in out
    modes = sorted((r.agent_key, r.mode, r.status) for r in fake_db.records)
    assert modes == [("dept:docs", "department", "succeeded"), ("drafter", "assignment", "succeeded")]
    # the member's model request is part of the supervisor's tally (lead: 2 requests, member: 1)
    assert c.deps.sub_requests == 3


async def test_unknown_and_unlisted_targets(fake_db):
    c = ctx(roster=[{"key": "helper", "kind": "agent", "name": "Helper", "about": ""}])
    out = await specialists._delegate(c, "ghost", "x")
    assert "Unknown specialist" in out and "helper" in out and "researcher" in out
    # listed in the roster but gone (or disabled) by the time it is called: reported, not raised
    out = await specialists._delegate(c, "helper", "x")
    assert "Could not delegate to Helper" in out


async def test_delegation_limit_applies_to_custom_agents(fake_db):
    fake_db.specs["helper"] = spec("helper")
    c = ctx(roster=[{"key": "helper", "kind": "agent", "name": "Helper", "about": ""}])
    with custom.custom_sub_agent.override(model=visible_tools_model([])):
        for _ in range(MAX_DELEGATIONS):
            await specialists._delegate(c, "helper", "x")
    assert "limit reached" in await specialists._delegate(c, "helper", "x")
    assert "cannot delegate" in await specialists._delegate(ctx(depth=1, roster=c.deps.roster), "helper", "x")


async def test_assign_guards(fake_db):
    members = [{"key": "drafter", "name": "Drafter", "about": ""}]
    fake_db.specs["drafter"] = spec("drafter")
    c = SimpleNamespace(deps=custom.apply_spec(deps(depth=1), spec("lead", members=members)))
    assert "Unknown member" in await custom._assign(c, "nobody", "x")
    with custom.custom_sub_agent.override(model=visible_tools_model([], "ok")):
        for _ in range(MAX_ASSIGNMENTS):
            assert "ok" in await custom._assign(c, "drafter", "x")
    assert "limit reached" in await custom._assign(c, "drafter", "x")
    deep = SimpleNamespace(deps=ChatDeps(user_id="u", workspace_id="w", depth=2, members=members))
    assert "cannot assign" in await custom._assign(deep, "drafter", "x")


async def test_failed_custom_agent_is_reported_not_raised(fake_db):
    fake_db.specs["helper"] = spec("helper")

    def broken(messages, info):
        raise RuntimeError("model exploded")

    c = ctx(roster=[{"key": "helper", "kind": "agent", "name": "Helper", "about": ""}])
    with custom.custom_sub_agent.override(model=FunctionModel(broken)):
        out = await specialists._delegate(c, "helper", "x")
    assert "could not finish" in out and "model exploded" in out
    assert fake_db.records[-1].status == "failed" and "model exploded" in fake_db.records[-1].error


async def test_prepare_functions_follow_deps():
    from pydantic_ai.tools import ToolDefinition

    td = ToolDefinition(name="delegate", description="base")
    c = ctx(roster=[{"key": "dept:ops", "kind": "department", "name": "Ops", "about": "runs things"}])
    out = await specialists._prepare_delegate(c, td)
    assert "dept:ops: Ops (department). runs things" in out.description
    assert (await specialists._prepare_delegate(ctx(), td)).description == "base"
    assign = ToolDefinition(name="assign", description="assign")
    assert await custom._prepare_assign(ctx(), assign) is None
    with_members = SimpleNamespace(deps=deps(members=[{"key": "m", "name": "M", "about": ""}]))
    assert "- m: M" in (await custom._prepare_assign(with_members, assign)).description


def test_usage_limits_are_fixed():
    # The sub-agent budget is code, not configuration a prompt could change.
    assert UsageLimits(request_limit=specialists.SPECIALIST_REQUESTS).request_limit == 12
    assert specialists.delegate.durable is False
    # The coder gets more steps only when it works on a code project.
    plain, project = SimpleNamespace(project_id=None), SimpleNamespace(project_id=uuid.uuid4())
    assert (
        specialists.budget("coder", project).request_limit,
        specialists.budget("coder", project).tool_calls_limit,
    ) == (24, 32)
    assert specialists.budget("coder", plain).request_limit == 12
    assert specialists.budget("researcher", project).tool_calls_limit == 16


def test_compact_history_leaves_out_old_tool_outputs():
    from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart

    msgs = [ModelRequest(parts=[UserPromptPart(content="task")])]
    for i in range(10):
        msgs.append(
            ModelResponse(
                parts=[ToolCallPart(tool_name="read_file", args={"path": f"f{i}"}, tool_call_id=f"c{i}")]
            )
        )
        msgs.append(
            ModelRequest(
                parts=[ToolReturnPart(tool_name="read_file", content="x" * 20_000, tool_call_id=f"c{i}")]
            )
        )
    out = specialists.compact_history(msgs)
    returns = [
        p for m in out if isinstance(m, ModelRequest) for p in m.parts if isinstance(p, ToolReturnPart)
    ]
    assert [p.tool_call_id for p in returns] == [f"c{i}" for i in range(10)]  # still paired with their calls
    left_out = [
        p for p in returns if str(p.content).startswith("[Earlier output of read_file (20000 characters)")
    ]
    assert 0 < len(left_out) <= 6 and returns[0] in left_out
    assert all(p.content == "x" * 20_000 for p in returns[-specialists.KEEP_RECENT_OUTPUTS :])
    total = sum(len(str(p.content)) for p in returns)
    assert total <= specialists.MAX_HISTORY_CHARS
    # A short history is not touched.
    short = msgs[:3]
    short[2].parts[0].content = "small"
    assert specialists.compact_history(short) is short and short[2].parts[0].content == "small"
