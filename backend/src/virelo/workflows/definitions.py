# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal workflow definitions. Workflow code must be deterministic: all I/O happens in activities."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, CancelledError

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

    from virelo.agents.activities import load_turn_agents, record_invocation
    from virelo.agents.attachment_tools import ATTACHMENT_MARKER
    from virelo.agents.chat import chat_agent
    from virelo.agents.custom import CUSTOM_AGENTS, apply_spec, custom_chat_agent, model_settings_for
    from virelo.agents.deps import ChatDeps
    from virelo.agents.media_links import ensure_media_links, tool_media_links
    from virelo.agents.spec import InvocationRecord, TurnAgentsInput
    from virelo.agents.specialists import SPECIALIST_AGENTS
    from virelo.byok.errors import describe_failure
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

# Turns started after the agents feature shipped load the bound custom agent and the delegation roster first.
# Older in-flight histories replay without that activity.
AGENTS_PATCH = "virelo-custom-agents-1"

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
    __pydantic_ai_agents__ = [chat_agent, *SPECIALIST_AGENTS.values(), *CUSTOM_AGENTS]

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
            session_id=ctx.session_id,
        )
        agent, run_kwargs, rec = chat_agent, {}, None
        if workflow.patched(AGENTS_PATCH):
            turn = await workflow.execute_activity(
                load_turn_agents,
                TurnAgentsInput(inp.run_id, inp.user_id, inp.workspace_id, inp.conversation_id),
                **DB_ACTIVITY,
            )
            if turn.error:
                await workflow.execute_activity(
                    fail_run, RunFailure(inp.run_id, inp.user_id, "failed", turn.error), **DB_ACTIVITY
                )
                return inp.run_id
            deps.run_id, deps.roster = inp.run_id, turn.roster
            rec = InvocationRecord(
                workspace_id=inp.workspace_id,
                user_id=inp.user_id,
                agent_key="supervisor",
                agent_name="Supervisor",
                mode="chat",
                status="failed",
                run_id=inp.run_id,
                end_of_turn=True,
            )
            if turn.bound is not None:
                # The conversation is bound to a custom agent: it answers instead of the supervisor.
                apply_spec(deps, turn.bound)
                deps.roster = []
                agent, run_kwargs = custom_chat_agent, {"model_settings": model_settings_for(turn.bound)}
                rec.agent_key, rec.agent_name = turn.bound.key, turn.bound.name
                rec.agent_id, rec.agent_version = turn.bound.id, turn.bound.version
        if inp.model:
            # An external model chosen for this turn (input, so replays choose the same one). The key is loaded
            # inside the model activity only (virelo.byok.resolver).
            run_kwargs["model"] = inp.model
        started = workflow.now()
        try:
            async with self.events:
                result = await agent.run(
                    ctx.prompt,
                    message_history=ModelMessagesTypeAdapter.validate_python(ctx.history),
                    deps=deps,
                    usage_limits=UsageLimits(
                        request_limit=s.agent_request_limit, tool_calls_limit=s.agent_max_tool_calls
                    ),
                    **run_kwargs,
                )
        except (asyncio.CancelledError, CancelledError):
            # Stop: a cancelled workflow raises asyncio.CancelledError at the awaited activity. Record it, or the
            # run stays "running" for ever (blocking the conversation with 409s and a concurrent-run slot).
            await self._cancelled(inp, rec, started, deps)
            raise
        except Exception as e:
            if isinstance(e, ActivityError) and isinstance(e.cause, CancelledError):
                await self._cancelled(inp, rec, started, deps)
                raise
            reason = describe_failure(e)  # an external provider's error as a clear sentence; else as before
            await self._record(rec, started, "failed", reason, deps)
            await workflow.execute_activity(
                fail_run,
                RunFailure(inp.run_id, inp.user_id, "failed", reason),
                **DB_ACTIVITY,
            )
            raise
        new = result.new_messages()
        u = result.usage
        output = result.output
        if isinstance(output, str):
            output = ensure_media_links(output, tool_media_links(new))
        title = ""
        if ctx.first_turn:
            # The title comes from the user's own words, not the note listing attached files.
            words = ctx.prompt.split(ATTACHMENT_MARKER, 1)[0]
            title = " ".join(words.split())[:80] or "New conversation"
        by_model = dict(deps.model_tokens)
        if inp.model_usage:
            by_model[inp.model_usage] = by_model.get(inp.model_usage, 0) + u.input_tokens + u.output_tokens
        await workflow.execute_activity(
            save_chat_turn,
            TurnResult(
                run_id=inp.run_id,
                user_id=inp.user_id,
                output=output,
                new_messages=ModelMessagesTypeAdapter.dump_python(new, mode="json"),
                parts=_display_parts(new),
                usage={
                    "input_tokens": u.input_tokens + deps.sub_input_tokens,
                    "output_tokens": u.output_tokens + deps.sub_output_tokens,
                    "requests": u.requests + deps.sub_requests,
                    "tool_calls": u.tool_calls,
                    "delegations": deps.delegations,
                    **({"by_model": by_model} if by_model else {}),
                },
                title_hint=title,
            ),
            **DB_ACTIVITY,
        )
        if rec is not None:
            rec.requests, rec.tool_calls = u.requests, u.tool_calls
            rec.input_tokens, rec.output_tokens = u.input_tokens, u.output_tokens
        await self._record(rec, started, "succeeded", "", deps)
        return inp.run_id

    async def _cancelled(self, inp: ChatTurnInput, rec, started, deps: ChatDeps) -> None:
        await self._record(rec, started, "cancelled", "Cancelled by user", deps)
        await workflow.execute_activity(
            fail_run, RunFailure(inp.run_id, inp.user_id, "cancelled", "Cancelled by user"), **DB_ACTIVITY
        )

    async def _record(self, rec, started, status: str, error: str, deps: ChatDeps) -> None:
        """Workforce history for this turn; also expires approvals the turn left pending. Best effort."""
        if rec is None:
            return
        rec.status, rec.error = status, error[:2000]
        rec.latency_ms = int((workflow.now() - started).total_seconds() * 1000)
        try:
            await workflow.execute_activity(record_invocation, rec, **DB_ACTIVITY)
        except Exception:
            workflow.logger.warning("could not record the agent invocation for run %s", rec.run_id)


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
