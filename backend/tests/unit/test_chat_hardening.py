# SPDX-License-Identifier: AGPL-3.0-or-later
"""Chat edge cases found in the pre-launch hardening pass (stop, long histories, ...)."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from pydantic_ai.models.openai import OpenAIChatModel
from temporalio.client import WorkflowFailureError
from temporalio.worker import Replayer, Worker

from tests.unit.test_agents_temporal import USER, WS, FakeDB, temporal  # noqa: F401  (fixture)
from virelo.workflows.activities import ChatTurnInput
from virelo.workflows.definitions import ChatTurnWorkflow

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture
def hanging_model(monkeypatch):
    """A model that never answers (a slow or stuck model server)."""
    started = asyncio.Event()

    async def request(self, messages, settings, params):
        started.set()
        await asyncio.sleep(3600)

    @asynccontextmanager
    async def request_stream(self, messages, settings, params, run_context=None):
        started.set()
        await asyncio.sleep(3600)
        yield None  # pragma: no cover

    monkeypatch.setattr(OpenAIChatModel, "request", request)
    monkeypatch.setattr(OpenAIChatModel, "request_stream", request_stream)
    return started


async def test_stopping_a_turn_marks_the_run_cancelled(temporal, hanging_model):  # noqa: F811
    """Stop while the model is answering: the run must leave 'running' (it used to stay there for ever,
    blocking the conversation with 409s and holding one of the user's concurrent-run slots)."""
    db = FakeDB()
    queue = f"q-{uuid.uuid4().hex[:8]}"
    run_id = str(uuid.uuid4())
    async with Worker(temporal, task_queue=queue, workflows=[ChatTurnWorkflow], activities=db.activities()):
        handle = await temporal.start_workflow(
            ChatTurnWorkflow.run,
            ChatTurnInput(run_id=run_id, workspace_id=WS, conversation_id=str(uuid.uuid4()), user_id=USER),
            id=f"chat-{run_id}",
            task_queue=queue,
            execution_timeout=timedelta(minutes=2),
        )
        await asyncio.wait_for(hanging_model.wait(), 60)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await asyncio.wait_for(handle.result(), 60)
    assert [(f.run_id, f.status) for f in db.failed] == [(run_id, "cancelled")], db.failed
    assert [r.status for r in db.records] == ["cancelled"]
    assert not db.saved
    history = await handle.fetch_history()
    await Replayer(workflows=[ChatTurnWorkflow], plugins=[PydanticAIPlugin()]).replay_workflow(history)
