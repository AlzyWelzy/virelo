# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real ChatTurn workflow on a local Temporal dev server, with custom agents.

Only the database activities and the model are fakes: activities with the production names are registered in
their place, and the OpenAI-compatible model class answers from a script. Everything else is production code:
the workflow, the durable agents and their activities, the approval wait (HandleDeferredToolCalls with a
resume token) and the signal that resolves it. Each finished workflow's history is then replayed against the
workflow code, which fails if the code is not deterministic.

The dev server is downloaded by temporalio on first use; without network access the tests are skipped.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
import pytest_asyncio
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin, resolve_external_event
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.tools import DeferredToolResults
from temporalio import activity
from temporalio.client import Client
from temporalio.worker import Replayer, Worker

from virelo.agents import custom
from virelo.agents.spec import (
    AgentSpec,
    InvocationRecord,
    SpecRequest,
    SpecResult,
    TurnAgents,
    TurnAgentsInput,
)
from virelo.workflows.activities import ChatTurnInput, RunFailure, TurnContext, TurnResult
from virelo.workflows.definitions import ChatTurnWorkflow

pytestmark = pytest.mark.asyncio(loop_scope="module")

WS, USER = str(uuid.uuid4()), str(uuid.uuid4())


# ---------------------------------------------------------------------------- scripted model


def _returns(messages: list[ModelMessage]) -> list[ToolReturnPart]:
    return [p for m in messages for p in getattr(m, "parts", []) if isinstance(p, ToolReturnPart)]


DELEGATE_DESCRIPTIONS: list[str] = []


def script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """One model for every agent in the turn; it recognises its role from the tools it is shown."""
    tools = {t.name for t in info.function_tools}
    rets = _returns(messages)
    if "delegate" in tools:  # the supervisor
        DELEGATE_DESCRIPTIONS.extend(t.description or "" for t in info.function_tools if t.name == "delegate")
        if not rets:
            args = {"specialist": "dept:docs", "task": "Write the release notes."}
            return ModelResponse(parts=[ToolCallPart("delegate", args, tool_call_id="d1")])
        return ModelResponse(parts=[TextPart(f"final <{rets[-1].model_response_str()}>")])
    if "assign" in tools:  # a department lead
        if not rets:
            args = {"member": "drafter", "task": "Draft them."}
            return ModelResponse(parts=[ToolCallPart("assign", args, tool_call_id="a1")])
        return ModelResponse(parts=[TextPart(f"lead summary <{rets[-1].model_response_str()}>")])
    if "calculate" in tools:  # a bound custom agent with an approval-gated tool
        if not rets:
            return ModelResponse(parts=[ToolCallPart("calculate", {"expression": "6*7"}, tool_call_id="c1")])
        return ModelResponse(parts=[TextPart(f"result <{rets[-1].model_response_str()}>")])
    return ModelResponse(parts=[TextPart(f"member wrote it; tools={sorted(tools)}")])


async def stream_script(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator:
    resp = script(messages, info)
    for i, part in enumerate(resp.parts):
        if isinstance(part, TextPart):
            yield part.content
        else:
            yield {
                i: DeltaToolCall(
                    name=part.tool_name, json_args=json.dumps(part.args), tool_call_id=part.tool_call_id
                )
            }


FAKE = FunctionModel(script, stream_function=stream_script)


@pytest.fixture
def scripted_model(monkeypatch):
    async def request(self, messages, settings, params):
        return await FAKE.request(messages, settings, params)

    @asynccontextmanager
    async def request_stream(self, messages, settings, params, run_context=None):
        async with FAKE.request_stream(messages, settings, params, run_context) as s:
            yield s

    monkeypatch.setattr(OpenAIChatModel, "request", request)
    monkeypatch.setattr(OpenAIChatModel, "request_stream", request_stream)


# ---------------------------------------------------------------------------- fake database activities


class FakeDB:
    def __init__(self) -> None:
        self.turn = TurnAgents()
        self.specs: dict[str, AgentSpec] = {}
        self.saved: list = []
        self.failed: list = []
        self.records: list = []
        self.approvals: list[dict] = []
        self.approval_stored = asyncio.Event()
        self.events: list[dict] = []

    def activities(self) -> list:
        @activity.defn(name="load_chat_turn")
        async def load_chat_turn(inp: ChatTurnInput) -> TurnContext:
            return TurnContext(prompt="Please help.", history=[], first_turn=True)

        @activity.defn(name="save_chat_turn")
        async def save_chat_turn(res: TurnResult) -> None:
            self.saved.append(res)

        @activity.defn(name="fail_run")
        async def fail_run(f: RunFailure) -> None:
            self.failed.append(f)

        @activity.defn(name="load_turn_agents")
        async def load_turn_agents(inp: TurnAgentsInput) -> TurnAgents:
            return self.turn

        @activity.defn(name="load_agent_spec")
        async def load_agent_spec(req: SpecRequest) -> SpecResult:
            s = self.specs.get(req.key)
            return SpecResult(spec=s) if s else SpecResult(error="missing")

        @activity.defn(name="record_invocation")
        async def record_invocation(rec: InvocationRecord) -> None:
            self.records.append(rec)

        return [
            load_chat_turn,
            save_chat_turn,
            fail_run,
            load_turn_agents,
            load_agent_spec,
            record_invocation,
        ]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def temporal():
    from temporalio.testing import WorkflowEnvironment

    try:
        env = await asyncio.wait_for(WorkflowEnvironment.start_local(namespace="default"), 120)
    except Exception as e:  # no network to download the dev server, unsupported platform, ...
        pytest.skip(f"Temporal dev server unavailable: {e}")
    target = env.client.service_client.config.target_host
    client = await Client.connect(target, namespace="default", plugins=[PydanticAIPlugin()])
    try:
        yield client
    finally:
        await env.shutdown()


async def follow(client: Client, handle, out: list[dict]) -> None:
    """Read the run's events the way the SSE endpoint does (also lets the workflow's stream drain at once)."""
    from virelo.agents.chat import durability
    from virelo.api.routers.chat import _event_json

    async for ev in durability.stream_agent_events(client, handle):
        if (data := _event_json(ev)) is not None:
            out.append(data)


async def run_turn(client: Client, db: FakeDB, on_running=None) -> tuple[str, object]:
    queue = f"q-{uuid.uuid4().hex[:8]}"
    run_id = str(uuid.uuid4())
    async with Worker(client, task_queue=queue, workflows=[ChatTurnWorkflow], activities=db.activities()):
        handle = await client.start_workflow(
            ChatTurnWorkflow.run,
            ChatTurnInput(run_id=run_id, workspace_id=WS, conversation_id=str(uuid.uuid4()), user_id=USER),
            id=f"chat-{run_id}",
            task_queue=queue,
            execution_timeout=timedelta(minutes=2),
        )
        reader = asyncio.create_task(follow(client, handle, db.events))
        if on_running:
            await on_running(handle)
        await asyncio.wait_for(handle.result(), 90)
        await asyncio.wait_for(reader, 30)
    history = await handle.fetch_history()
    await Replayer(workflows=[ChatTurnWorkflow], plugins=[PydanticAIPlugin()]).replay_workflow(history)
    return run_id, handle


# ---------------------------------------------------------------------------- tests


async def test_bound_custom_agent_waits_for_approval(temporal, scripted_model, monkeypatch):
    db = FakeDB()
    db.turn = TurnAgents(
        bound=AgentSpec(
            id=str(uuid.uuid4()),
            key="calc-bot",
            name="Calc bot",
            version=2,
            tools=["calculate", "current_datetime"],
            approval_tools=["calculate"],
        )
    )

    async def store(**kw):  # the approval handler's database write, inside its activity
        db.approvals.append(kw)
        db.approval_stored.set()

    monkeypatch.setattr(custom, "_store", store)

    async def approve(handle):
        await asyncio.wait_for(db.approval_stored.wait(), 60)
        (req,) = db.approvals
        assert req["calls"] == [("c1", "calculate", {"expression": "6*7"})]
        assert req["agent_name"] == "Calc bot"
        await asyncio.sleep(0.5)
        desc = await handle.describe()
        assert desc.status.name == "RUNNING"  # paused on the approval, not finished
        await resolve_external_event(temporal, req["token"], DeferredToolResults(approvals={"c1": True}))

    run_id, _ = await run_turn(temporal, db, on_running=approve)
    (saved,) = db.saved
    assert "6*7 = 42" in saved.output, saved.output
    assert any(p["type"] == "tool_call" and p["name"] == "calculate" for p in saved.parts)
    (rec,) = db.records
    assert (rec.agent_key, rec.mode, rec.status, rec.agent_version, rec.end_of_turn) == (
        "calc-bot",
        "chat",
        "succeeded",
        2,
        True,
    )
    assert rec.run_id == run_id and rec.requests == 2 and not db.failed
    # what the browser sees over SSE: the call, the pause for approval, the result and the answer
    types = [e["type"] for e in db.events]
    assert {"type": "approval_required", "tools": ["calculate"]} in db.events, db.events
    assert types.index("tool_call") < types.index("approval_required") < types.index("tool_result")
    assert "text" in types and types[-1] == "model_done"


async def test_denied_tool_call_is_reported_to_the_model(temporal, scripted_model, monkeypatch):
    db = FakeDB()
    db.turn = TurnAgents(
        bound=AgentSpec(
            id=str(uuid.uuid4()),
            key="calc-bot",
            name="Calc bot",
            version=1,
            tools=["calculate"],
            approval_tools=["calculate"],
        )
    )

    async def store(**kw):
        db.approvals.append(kw)
        db.approval_stored.set()

    monkeypatch.setattr(custom, "_store", store)

    async def deny(handle):
        from pydantic_ai.tools import ToolDenied

        await asyncio.wait_for(db.approval_stored.wait(), 60)
        decision = DeferredToolResults(
            approvals={"c1": ToolDenied("A person denied this tool call. not now")}
        )
        await resolve_external_event(temporal, db.approvals[0]["token"], decision)

    await run_turn(temporal, db, on_running=deny)
    out = db.saved[0].output
    assert "denied" in out and "not now" in out and "42" not in out


async def test_supervisor_delegates_to_a_department(temporal, scripted_model):
    db = FakeDB()
    db.turn = TurnAgents(roster=[{"key": "dept:docs", "kind": "department", "name": "Docs", "about": "docs"}])
    db.specs["dept:docs"] = AgentSpec(
        id=str(uuid.uuid4()),
        key="dept:docs",
        name="Docs lead",
        version=1,
        department="Docs",
        members=[{"key": "drafter", "name": "Drafter", "about": "drafts"}],
    )
    db.specs["drafter"] = AgentSpec(
        id=str(uuid.uuid4()), key="drafter", name="Drafter", version=4, tools=["current_datetime"]
    )

    DELEGATE_DESCRIPTIONS.clear()
    await run_turn(temporal, db)
    (saved,) = db.saved
    # the supervisor was offered this workspace's department, next to the built-in specialists
    assert DELEGATE_DESCRIPTIONS and all(
        "- dept:docs: Docs (department). docs" in d for d in DELEGATE_DESCRIPTIONS
    )
    assert "- researcher:" in DELEGATE_DESCRIPTIONS[0]
    # supervisor -> department lead -> member, and back up
    assert "final <[Docs lead (Docs department)]" in saved.output
    assert "lead summary <[Drafter]" in saved.output and "member wrote it" in saved.output
    # the member saw only its own tools; it was given no assign or delegate tool
    assert "tools=['current_datetime']" in saved.output
    assert saved.usage["delegations"] == 1
    assert saved.usage["requests"] == 2 + 2 + 1  # supervisor + lead + member
    kinds = sorted((r.agent_key, r.mode, r.status) for r in db.records)
    assert kinds == [
        ("dept:docs", "department", "succeeded"),
        ("drafter", "assignment", "succeeded"),
        ("supervisor", "chat", "succeeded"),
    ]


async def test_disabled_bound_agent_fails_the_turn_cleanly(temporal, scripted_model):
    db = FakeDB()
    db.turn = TurnAgents(error="This conversation uses the agent X, which is disabled.")
    await run_turn(temporal, db)
    assert not db.saved and db.failed and "disabled" in db.failed[0].error


async def test_production_worker_registers_everything(temporal):
    """worker.py's main worker: no duplicate activity or workflow names once the agents are added."""
    from virelo.agents.activities import AGENT_ACTIVITIES
    from virelo.jobs import handlers  # noqa: F401  (registers job kinds)
    from virelo.jobs.base import KINDS
    from virelo.jobs.runtime import JOB_ACTIVITIES, JobWorkflow
    from virelo.workflows.activities import ALL_ACTIVITIES
    from virelo.workflows.definitions import ALL_WORKFLOWS

    assert KINDS["agents.draft"].queue == "cpu-default"
    async with Worker(
        temporal,
        task_queue=f"q-{uuid.uuid4().hex[:8]}",
        workflows=[*ALL_WORKFLOWS, JobWorkflow],
        activities=[*ALL_ACTIVITIES, *JOB_ACTIVITIES, *AGENT_ACTIVITIES],
    ):
        pass
