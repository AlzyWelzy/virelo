# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal workflow definitions. Workflow code must be deterministic: all I/O happens in activities."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import CancelledError

with workflow.unsafe.imports_passed_through():
    from pydantic_ai import UsageLimits
    from pydantic_ai.durable_exec.temporal import AgentEventStream, PydanticAIWorkflow
    from pydantic_ai.messages import (
        ModelMessagesTypeAdapter,
        TextPart,
        ThinkingPart,
        ToolCallPart,
        ToolReturnPart,
    )

    from virelo.agents.chat import chat_agent
    from virelo.agents.deps import ChatDeps
    from virelo.agents.specialists import SPECIALIST_AGENTS
    from virelo.config import get_settings
    from virelo.workflows.activities import (
        ChatTurnInput,
        RunFailure,
        TurnResult,
        deliver_email,
        fail_run,
        load_chat_turn,
        save_chat_turn,
    )

DB_ACTIVITY = dict(
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy=RetryPolicy(maximum_attempts=10, initial_interval=timedelta(seconds=1)),
)


def _display_parts(messages) -> list[dict]:
    """Tool calls/results and reasoning, in order, for the UI."""
    out: list[dict] = []
    for m in messages:
        for p in getattr(m, "parts", []):
            if isinstance(p, ToolCallPart):
                out.append(
                    {"type": "tool_call", "id": p.tool_call_id, "name": p.tool_name, "args": p.args_as_dict()}
                )
            elif isinstance(p, ToolReturnPart):
                content = p.model_response_str()
                out.append(
                    {
                        "type": "tool_result",
                        "id": p.tool_call_id,
                        "name": p.tool_name,
                        "content": content[:4000],
                    }
                )
            elif isinstance(p, ThinkingPart) and p.content:
                out.append({"type": "thinking", "content": p.content[:8000]})
            elif isinstance(p, TextPart):
                pass
    return out


@workflow.defn(name="ChatTurn")
class ChatTurnWorkflow(PydanticAIWorkflow):
    __pydantic_ai_agents__ = [chat_agent, *SPECIALIST_AGENTS.values()]

    @workflow.init
    def __init__(self, inp: ChatTurnInput) -> None:
        # Hosts the Workflow Stream that the API's SSE endpoint subscribes to.
        self.events = AgentEventStream(drain_timeout=timedelta(seconds=30))

    @workflow.run
    async def run(self, inp: ChatTurnInput) -> str:
        ctx = await workflow.execute_activity(load_chat_turn, inp, **DB_ACTIVITY)
        s = get_settings()
        deps = ChatDeps(
            user_id=inp.user_id,
            workspace_id=inp.workspace_id,
            project_id=ctx.project_id,
            project_name=ctx.project_name,
        )
        try:
            async with self.events:
                result = await chat_agent.run(
                    ctx.prompt,
                    message_history=ModelMessagesTypeAdapter.validate_python(ctx.history),
                    deps=deps,
                    usage_limits=UsageLimits(
                        request_limit=s.agent_request_limit, tool_calls_limit=s.agent_max_tool_calls
                    ),
                )
        except CancelledError:
            await workflow.execute_activity(
                fail_run, RunFailure(inp.run_id, inp.user_id, "cancelled", "Cancelled by user"), **DB_ACTIVITY
            )
            raise
        except Exception as e:
            await workflow.execute_activity(
                fail_run,
                RunFailure(inp.run_id, inp.user_id, "failed", f"{type(e).__name__}: {e}"),
                **DB_ACTIVITY,
            )
            raise
        new = result.new_messages()
        u = result.usage()
        title = ""
        if ctx.first_turn:
            title = " ".join(ctx.prompt.split())[:80] or "New conversation"
        await workflow.execute_activity(
            save_chat_turn,
            TurnResult(
                run_id=inp.run_id,
                user_id=inp.user_id,
                output=result.output,
                new_messages=ModelMessagesTypeAdapter.dump_python(new, mode="json"),
                parts=_display_parts(new),
                usage={
                    "input_tokens": u.input_tokens + deps.sub_input_tokens,
                    "output_tokens": u.output_tokens + deps.sub_output_tokens,
                    "requests": u.requests + deps.sub_requests,
                    "tool_calls": u.tool_calls,
                    "delegations": deps.delegations,
                },
                title_hint=title,
            ),
            **DB_ACTIVITY,
        )
        return inp.run_id


@workflow.defn(name="SendEmail")
class SendEmailWorkflow:
    @workflow.run
    async def run(self, outbox_id: str) -> str:
        return await workflow.execute_activity(
            deliver_email,
            outbox_id,
            start_to_close_timeout=timedelta(seconds=90),
            retry_policy=RetryPolicy(
                maximum_attempts=8,
                initial_interval=timedelta(seconds=10),
                backoff_coefficient=3.0,
                maximum_interval=timedelta(hours=1),
            ),
        )


ALL_WORKFLOWS = [ChatTurnWorkflow, SendEmailWorkflow]
