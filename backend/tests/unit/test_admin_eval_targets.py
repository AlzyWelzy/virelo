# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
import contextlib
import uuid

import pytest
from pydantic import ValidationError
from pydantic_ai.models.test import TestModel

from virelo.api.routers.evals import CaseIn, parse_jsonl, to_jsonl
from virelo.db.models_admin import EvalCase
from virelo.evals import targets as T

U, W = uuid.uuid4(), uuid.uuid4()


def test_target_validation():
    assert T.Target(type="specialist", specialist="planner").label() == "specialist:planner"
    assert T.Target(type="chat", specialist="planner").specialist is None
    with pytest.raises(ValidationError):
        T.Target(type="specialist", specialist="astrologer")
    with pytest.raises(ValidationError):
        T.Target(type="shell")
    kinds = {(t["type"], t.get("specialist")) for t in T.available_targets()}
    assert ("chat", None) in kinds and ("knowledge", None) in kinds and ("specialist", "researcher") in kinds


def test_describe_records_versions():
    d = T.describe(T.Target(type="specialist", specialist="planner"))
    assert len(d["prompt_version"]) == 12 and d["tools"] == ["current_datetime"]
    chat = T.describe(T.Target(type="chat"))
    assert "delegate" in chat["tools"] and "search_knowledge" in chat["tools"]


async def test_specialist_target():
    from virelo.agents.specialists import SPECIALIST_AGENTS

    with SPECIALIST_AGENTS["planner"].override(
        model=TestModel(custom_output_text="1. Pack. 2. Go.", call_tools=[])
    ):
        out = await T.run_target(T.Target(type="specialist", specialist="planner"), U, W, "Plan a picnic")
    assert out.output == "1. Pack. 2. Go." and not out.error and out.usage["requests"] == 1
    assert out.latency_s >= 0


async def test_chat_target_records_tool_trace(monkeypatch):
    seen = {}

    async def fake_roster(user_id, ws):
        seen["roster_as"] = (user_id, ws)
        return [{"key": "helper", "kind": "agent", "name": "Helper", "about": ""}]

    monkeypatch.setattr(T, "load_roster", fake_roster)
    agent = T.eval_chat_agent()
    with agent.override(model=TestModel(custom_output_text="It is 4.", call_tools=["calculate"])):
        out = await T.run_target(T.Target(type="chat"), U, W, "What is 2+2?")
    assert out.output == "It is 4." and not out.error
    assert [s["type"] for s in out.trace] == ["tool_call", "tool_result"] and out.trace[0][
        "name"
    ] == "calculate"
    assert seen["roster_as"] == (U, W)  # the roster is read as the run's user


def test_chat_target_has_no_media_tools():
    tools = set(T.eval_chat_agent()._function_toolset.tools)
    assert "calculate" in tools and "delegate" in tools
    assert not tools & {"create_image", "create_speech", "create_video"}


def test_agent_target_validation():
    t = T.Target(type="agent", agent="dept:sales", specialist="planner", collection_ids=[uuid.uuid4()])
    assert t.label() == "agent:dept:sales" and t.specialist is None and t.collection_ids is None
    for bad in (None, "", "Bad Slug", "../x", "dept:", "a" * 80):
        with pytest.raises(ValidationError):
            T.Target(type="agent", agent=bad)
    assert T.Target(type="chat", agent="helper").agent is None


def _spec(**kw):
    from virelo.agents.spec import AgentSpec

    base = dict(id=str(uuid.uuid4()), key="helper", name="Helper", version=2, instructions="Be exact.")
    base.update(kw)
    return AgentSpec(**base)


async def test_agent_target_runs_the_custom_agent_as_the_user(monkeypatch):
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel

    from virelo.agents import custom
    from virelo.agents.spec import SpecResult

    loaded = {}

    async def fake_load(user_id, ws, key):
        loaded["as"] = (user_id, ws, key)
        return SpecResult(spec=_spec(tools=["calculate"], approval_tools=["calculate"]))

    async def must_not_store(**kw):
        raise AssertionError("an evaluation must never wait for an approval")

    monkeypatch.setattr(T, "load_agent", fake_load)
    monkeypatch.setattr(custom, "_store", must_not_store)

    def fn(messages, info):
        rets = [p for m in messages for p in getattr(m, "parts", []) if isinstance(p, ToolReturnPart)]
        if not rets:
            return ModelResponse(parts=[ToolCallPart("calculate", {"expression": "6*7"}, tool_call_id="c1")])
        return ModelResponse(parts=[TextPart(f"tool said: {rets[-1].model_response_str()}")])

    with custom.custom_sub_agent.override(model=FunctionModel(fn)):
        out = await T.run_target(T.Target(type="agent", agent="helper"), U, W, "6 times 7?")
    assert loaded["as"] == (U, W, "helper")
    assert not out.error and "42" not in out.output  # the approval-gated call was denied, not executed
    assert out.trace and out.trace[0]["name"] == "calculate"


async def test_agent_target_missing_agent_is_a_case_error(monkeypatch):
    from virelo.agents.spec import SpecResult

    async def fake_load(user_id, ws, key):
        return SpecResult(error=f"No agent {key!r} in this workspace.")

    monkeypatch.setattr(T, "load_agent", fake_load)
    out = await T.run_target(T.Target(type="agent", agent="other-ws-agent"), U, W, "hi")
    assert out.error.startswith("No agent") and out.output == ""


def test_describe_agent_records_its_version():
    d = T.describe(T.Target(type="agent", agent="helper"), _spec(tools=["web_search", "calculate"]))
    assert d["agent_version"] == 2 and d["tools"] == ["calculate", "web_search"]
    assert (
        d["prompt_version"]
        != T.describe(T.Target(type="agent", agent="helper"), _spec(version=3))["prompt_version"]
    )


async def test_failures_and_timeouts_are_recorded(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("model server down")

    monkeypatch.setattr(T, "_run", boom)
    out = await T.run_target(T.Target(type="chat"), U, W, "x")
    assert "model server down" in out.error and out.output == ""

    async def slow(*a, **k):
        await asyncio.sleep(5)

    monkeypatch.setattr(T, "_run", slow)
    monkeypatch.setattr(T, "CASE_TIMEOUT_S", 0.05)
    out = await T.run_target(T.Target(type="chat"), U, W, "x")
    assert "Timed out" in out.error


async def test_knowledge_target_runs_as_the_user(monkeypatch):
    import virelo.db
    import virelo.knowledge.search as ks

    seen = {}

    @contextlib.asynccontextmanager
    async def fake_session(user_id=None, *, is_admin=False):
        seen["user"], seen["admin"] = user_id, is_admin
        yield object()

    async def fake_search(s, ws, q, **kw):
        seen["ws"], seen["kw"] = ws, kw
        return [ks.Hit(1, "d1", "Handbook", "c1", "Holidays are 25 days.", {"page": 3}, 0.91)]

    monkeypatch.setattr(virelo.db, "db_session", fake_session)
    monkeypatch.setattr(ks, "search", fake_search)
    out = await T.run_target(T.Target(type="knowledge", k=3, rerank=False), U, W, "holidays?")
    assert seen["user"] == U and seen["admin"] is False and seen["ws"] == W
    assert seen["kw"]["k"] == 3 and seen["kw"]["use_rerank"] is False
    assert "Handbook (page 3)" in out.output and "25 days" in out.output and out.usage["results"] == 1


def test_case_validation_and_jsonl_roundtrip():
    c = CaseIn(
        input="2+2?",
        expected="4",
        tags=[" math ", "math", "easy"],
        checks=[{"type": "regex", "pattern": r"\b4\b"}],
    )
    assert c.tags == ["math", "easy"]
    with pytest.raises(ValidationError):
        CaseIn(input="x", checks=[{"type": "regex", "pattern": "("}])
    with pytest.raises(ValidationError):
        CaseIn(input="")

    text = (
        '{"input": "Capital of France?", "expected": "Paris", "tags": ["geo"]}\n'
        "\n"
        '{"input": "Return JSON", "checks": [{"type": "json_schema", "schema": {"type": "object"}}], "id": "ignored"}\n'
    )
    cases, errors = parse_jsonl(text)
    assert not errors and len(cases) == 2 and cases[1].checks[0]["schema"] == {"type": "object"}
    rows = [
        EvalCase(input=x.input, expected=x.expected, rubric=x.rubric, checks=x.checks, tags=x.tags)
        for x in cases
    ]
    again, errors = parse_jsonl(to_jsonl(rows))
    assert not errors and [x.model_dump() for x in again] == [x.model_dump() for x in cases]


def test_jsonl_errors_have_line_numbers():
    cases, errors = parse_jsonl('{"input": "ok"}\nnot json\n[1, 2]\n{"expected": "no input"}\n')
    assert len(cases) == 1
    assert [e["line"] for e in errors] == [2, 3, 4]
    assert "input" in errors[2]["error"]
