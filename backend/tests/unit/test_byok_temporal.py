# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real ChatTurn workflow on a local Temporal dev server, answering with an external (bring-your-own-key)
model. No provider is contacted: the provider's HTTP API is an httpx2.MockTransport that speaks the OpenAI Chat
Completions protocol (streamed), and the "key" is a made-up string.

What is checked: the model choice travels in the workflow input; the key reaches the provider's Authorization
header but never the workflow history; usage is recorded under the external model's label; a 401 ends the run at
once (no twenty-minute retry loop) with a clear, key-free message; replays are deterministic.

The dev server is downloaded by temporalio on first use; without network access the tests are skipped.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import uuid
from datetime import timedelta

import httpx2
import pytest
import pytest_asyncio
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio import activity
from temporalio.client import Client
from temporalio.worker import Replayer, Worker

from virelo.agents.spec import InvocationRecord, SpecRequest, SpecResult, TurnAgents, TurnAgentsInput
from virelo.byok import service
from virelo.byok.catalog import make_ref, usage_label
from virelo.byok.models import build_model
from virelo.workflows.activities import ChatTurnInput, RunFailure, TurnContext, TurnResult
from virelo.workflows.definitions import ChatTurnWorkflow

pytestmark = pytest.mark.asyncio(loop_scope="module")

WS, USER = str(uuid.uuid4()), str(uuid.uuid4())
PROVIDER = uuid.uuid4()
KEY = "sk-test-0123456789abcdefWXYZ"  # not a real key; nothing leaves this process
MODEL = "mock-model-1"


def _chunk(delta: dict | None = None, finish: str | None = None, usage: dict | None = None) -> str:
    body: dict = {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 0, "model": MODEL}
    body["choices"] = [] if usage else [{"index": 0, "delta": delta or {}, "finish_reason": finish}]
    if usage:
        body["usage"] = usage
    return f"data: {json.dumps(body)}\n\n"


class FakeProvider:
    """An OpenAI-compatible endpoint in memory: answers every request, or fails with a status."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.status != 200:
            err = {
                "error": {"message": f"Incorrect API key provided: {KEY[:6]}***{KEY[-4:]}", "type": "auth"}
            }
            return httpx2.Response(self.status, json=err)
        body = json.loads(request.content)
        assert body["model"] == MODEL
        if not body.get("stream"):
            return httpx2.Response(
                200,
                json={
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "created": 0,
                    "model": MODEL,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Hello from outside."},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16},
                },
            )
        sse = (
            _chunk({"role": "assistant", "content": "Hello from"})
            + _chunk({"content": " outside."})
            + _chunk({}, "stop")
            + _chunk(usage={"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16})
            + "data: [DONE]\n\n"
        )
        return httpx2.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})


class FakeDB:
    def __init__(self) -> None:
        self.saved: list[TurnResult] = []
        self.failed: list[RunFailure] = []
        self.records: list[InvocationRecord] = []

    def activities(self) -> list:
        @activity.defn(name="load_chat_turn")
        async def load_chat_turn(inp: ChatTurnInput) -> TurnContext:
            return TurnContext(prompt="Say hello.", history=[], first_turn=True)

        @activity.defn(name="save_chat_turn")
        async def save_chat_turn(res: TurnResult) -> None:
            self.saved.append(res)

        @activity.defn(name="fail_run")
        async def fail_run(f: RunFailure) -> None:
            self.failed.append(f)

        @activity.defn(name="load_turn_agents")
        async def load_turn_agents(inp: TurnAgentsInput) -> TurnAgents:
            return TurnAgents()

        @activity.defn(name="load_agent_spec")
        async def load_agent_spec(req: SpecRequest) -> SpecResult:
            return SpecResult(error="missing")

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


@pytest.fixture
def provider(monkeypatch):
    """Replace the database lookup of the activity side: the key and endpoint a workspace stored."""
    fake = FakeProvider()
    opened: list[tuple[str, str, str]] = []

    async def open_model(user_id: str, workspace_id: str, ref: str):
        opened.append((user_id, workspace_id, ref))
        from temporalio import activity as act

        assert act.in_activity(), "the key must only be loaded inside an activity"
        return build_model(
            "openai_compatible",
            MODEL,
            key=KEY,
            base_url="https://models.example.test/v1",
            provider_label="Test provider",
            transport=httpx2.MockTransport(fake),
        )

    monkeypatch.setattr(service, "open_model", open_model)
    fake.opened = opened  # type: ignore[attr-defined]
    return fake


async def run_turn(client: Client, db: FakeDB, ref: str) -> tuple[str, object]:
    queue = f"q-{uuid.uuid4().hex[:8]}"
    run_id = str(uuid.uuid4())
    async with Worker(client, task_queue=queue, workflows=[ChatTurnWorkflow], activities=db.activities()):
        handle = await client.start_workflow(
            ChatTurnWorkflow.run,
            ChatTurnInput(
                run_id=run_id,
                workspace_id=WS,
                conversation_id=str(uuid.uuid4()),
                user_id=USER,
                model=ref,
                model_usage=usage_label("openai_compatible", MODEL),
            ),
            id=f"chat-{run_id}",
            task_queue=queue,
            execution_timeout=timedelta(minutes=2),
        )
        # A failed turn fails the workflow; the test inspects what was recorded.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(handle.result(), 90)
    history = await handle.fetch_history()
    await Replayer(workflows=[ChatTurnWorkflow], plugins=[PydanticAIPlugin()]).replay_workflow(history)
    return run_id, history


async def test_turn_on_an_external_model(temporal, provider):
    db = FakeDB()
    ref = make_ref("openai_compatible", PROVIDER, MODEL)
    _, history = await run_turn(temporal, db, ref)

    assert not db.failed, db.failed
    (saved,) = db.saved
    assert saved.output == "Hello from outside."
    # usage of the external model is recorded under its own label
    assert saved.usage["by_model"] == {"ext:openai_compatible:mock-model-1": 16}
    assert saved.usage["input_tokens"] == 11 and saved.usage["output_tokens"] == 5
    # the provider got the key, as a bearer token, on its own endpoint
    assert provider.requests, "the provider was never called"
    req = provider.requests[0]
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert str(req.url) == "https://models.example.test/v1/chat/completions"
    # the activity loaded the model as the run's user, in the run's workspace, by the ref from the input
    assert provider.opened == [(USER, WS, ref)] * len(provider.requests)
    # the workflow history has the choice but never the key (payloads are base64 in the JSON form)
    raw = history.to_json()
    blob = raw + "".join(
        base64.b64decode(m).decode("utf-8", "replace")
        for m in re.findall(r'"data": "([A-Za-z0-9+/=]+)"', raw)
    )
    assert ref in blob
    assert KEY not in blob and KEY[-8:] not in blob


async def test_rejected_key_fails_once_with_a_clear_message(temporal, provider):
    provider.status = 401
    db = FakeDB()
    await run_turn(temporal, db, make_ref("openai_compatible", PROVIDER, MODEL))

    assert not db.saved
    (failure,) = db.failed
    assert failure.status == "failed"
    assert "Test provider rejected the API key (HTTP 401)" in failure.error, failure.error
    assert KEY not in failure.error and KEY[-4:] not in failure.error
    # no retry loop: the SDK's own retries at most, not Temporal's twenty-minute budget
    assert 1 <= len(provider.requests) <= 3


async def test_switched_off_mid_run_refuses_clearly(temporal, monkeypatch):
    from virelo.byok.errors import ExternalModelUnavailable

    async def open_model(user_id, workspace_id, ref):
        raise ExternalModelUnavailable("External AI providers are switched off on this installation.")

    monkeypatch.setattr(service, "open_model", open_model)
    db = FakeDB()
    await run_turn(temporal, db, make_ref("openai_compatible", PROVIDER, MODEL))
    (failure,) = db.failed
    assert failure.error == "External AI providers are switched off on this installation."
