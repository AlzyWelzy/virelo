# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an evaluation run executes for each case: the chat agent (supervisor), one built-in specialist, one of the
workspace's custom agents or departments, or a knowledge-base search.

Targets always act as the user who started the run, with that user's row-level security, so an evaluation can
never read another workspace's documents or run another workspace's agents. Evaluations have no person to ask:
tool calls that need approval are denied, and the media tools (which would queue GPU jobs for every case) are
not given to the chat agent under test.
"""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

CASE_TIMEOUT_S = 300
# A custom agent's slug, or dept:<slug> for a department (agents/config.py SLUG_RE).
AGENT_KEY_RE = re.compile(r"^(dept:)?[a-z0-9][a-z0-9_-]{0,59}\Z")


class Target(BaseModel):
    type: Literal["chat", "specialist", "agent", "knowledge"]
    specialist: str | None = Field(default=None, max_length=40)
    agent: str | None = Field(default=None, max_length=70)
    k: int = Field(default=5, ge=1, le=20)
    collection_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)
    rerank: bool = True
    # One of the workspace's external models (docs/EXTERNAL_PROVIDERS.md) instead of the local model (or, for an
    # agent target, instead of the agent's own model). None: the local model (or the agent's configuration).
    model_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _check(self) -> Target:
        from virelo.agents.specialists import BY_NAME

        if self.type == "specialist":
            if self.specialist not in BY_NAME:
                raise ValueError(f"unknown specialist; choose one of: {', '.join(BY_NAME)}")
        else:
            self.specialist = None
        if self.type == "agent":
            if not self.agent or not AGENT_KEY_RE.match(self.agent):
                raise ValueError("agent must be a custom agent's slug or dept:<department slug>")
        else:
            self.agent = None
        if self.type != "knowledge":
            self.collection_ids = None
        else:
            self.model_id = None
        return self

    def label(self) -> str:
        if self.type == "specialist":
            return f"specialist:{self.specialist}"
        if self.type == "agent":
            return f"agent:{self.agent}"
        return self.type


@dataclass
class Outcome:
    output: str = ""
    error: str = ""
    latency_s: float = 0.0
    usage: dict[str, Any] = field(default_factory=dict)
    trace: list[dict[str, Any]] = field(default_factory=list)


def available_targets() -> list[dict[str, Any]]:
    from virelo.agents.specialists import SPECIALISTS

    return [
        {
            "type": "chat",
            "label": "Chat agent (supervisor)",
            "about": "The assistant users chat with, with its tools (except media creation) and delegation.",
        },
        *[
            {"type": "specialist", "specialist": s.name, "label": s.title, "about": s.about}
            for s in SPECIALISTS
        ],
        {
            "type": "knowledge",
            "label": "Knowledge search",
            "about": "Hybrid search over this workspace's knowledge base; the output is the ranked passages.",
        },
    ]


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


_eval_chat_agent = None


def eval_chat_agent():
    """The supervisor with the same model, instructions and tools as in chat, but without the Temporal event
    stream (an evaluation runs inside a job activity, not a chat workflow) and without the media tools: an
    evaluation must not queue an image or video job for every case."""
    global _eval_chat_agent
    if _eval_chat_agent is None:
        from pydantic_ai import Agent

        from virelo.agents.chat import INSTRUCTIONS, chat_agent
        from virelo.agents.common import build_model
        from virelo.agents.deps import ChatDeps
        from virelo.agents.knowledge_tools import search_knowledge
        from virelo.agents.specialists import delegate
        from virelo.agents.tools import ALL_TOOLS
        from virelo.byok.resolver import byok_capability
        from virelo.research.tools import RESEARCH_TOOLS

        _eval_chat_agent = Agent(
            build_model(),
            name="virelo_chat_eval",
            deps_type=ChatDeps,
            instructions=INSTRUCTIONS,
            tools=[*ALL_TOOLS, *RESEARCH_TOOLS, search_knowledge, delegate],
            model_settings=chat_agent.model_settings,
            capabilities=[byok_capability()],
        )
    return _eval_chat_agent


async def load_agent(user_id: uuid.UUID, workspace_id: uuid.UUID, key: str):
    """A custom agent's (or department's) current configuration, read as the user (row-level security): an
    agent of another workspace does not exist for them. Returns agents.spec.SpecResult."""
    from virelo.agents import activities

    return await activities.load_spec(user_id, workspace_id, key, purpose="member")


async def load_roster(user_id: uuid.UUID, workspace_id: uuid.UUID) -> list[dict[str, str]]:
    """The delegation roster (enabled custom agents and departments), read as the user."""
    from virelo.agents.activities import roster
    from virelo.db import db_session

    async with db_session(user_id) as s:
        return await roster(s, workspace_id)


def describe_agent(spec: Any) -> dict[str, Any]:
    """Version information for a custom agent target: its config version and a hash of its instructions."""
    return {
        "agent_id": spec.id,
        "agent_name": spec.name,
        "agent_version": spec.version,
        "department": spec.department or None,
        "prompt_version": _hash(f"{spec.version}:{spec.instructions}"),
        "tools": sorted(spec.tools),
        "approval_tools": sorted(spec.approval_tools),
    }


def _agent_for(target: Target):
    if target.type == "chat":
        return eval_chat_agent()
    from virelo.agents.specialists import SPECIALIST_AGENTS

    return SPECIALIST_AGENTS[target.specialist or ""]


def describe(target: Target, agent_spec: Any = None) -> dict[str, Any]:
    """Version information recorded with a run: prompt version (hash of the instructions) and tools."""
    from virelo.config import get_settings

    s = get_settings()
    info: dict[str, Any] = {"target": target.model_dump(mode="json"), "llm_model": s.llm_model}
    if agent_spec is not None and getattr(agent_spec, "model_usage", "") and target.model_id is None:
        info["external_model"] = agent_spec.model_usage
    if target.type == "agent":
        if agent_spec is not None:
            info.update(describe_agent(agent_spec))
        return info
    if target.type == "knowledge":
        info.update(prompt_version=None, tools=["search"], embedding="bge-m3", reranker="bge-reranker-v2-m3")
        return info
    if target.type == "chat":
        from virelo.agents.chat import INSTRUCTIONS

        instructions = INSTRUCTIONS
    else:
        from virelo.agents.specialists import BY_NAME

        instructions = BY_NAME[target.specialist or ""].instructions
    agent = _agent_for(target)
    tools = sorted(agent._function_toolset.tools) if hasattr(agent, "_function_toolset") else []
    info.update(prompt_version=_hash(instructions), tools=tools)
    return info


def _trace(messages: list[Any]) -> list[dict[str, Any]]:
    from pydantic_ai.messages import ToolCallPart, ToolReturnPart

    out: list[dict[str, Any]] = []
    for m in messages:
        for p in getattr(m, "parts", []):
            if isinstance(p, ToolCallPart):
                out.append({"type": "tool_call", "name": p.tool_name, "args": p.args_as_dict()})
            elif isinstance(p, ToolReturnPart):
                out.append(
                    {"type": "tool_result", "name": p.tool_name, "content": p.model_response_str()[:2000]}
                )
    return out[:60]


async def run_target(target: Target, user_id: uuid.UUID, workspace_id: uuid.UUID, prompt: str) -> Outcome:
    """Execute one case. Never raises for a failing case: the error is recorded on the outcome."""
    import asyncio

    start = time.perf_counter()
    try:
        out = await asyncio.wait_for(_run(target, user_id, workspace_id, prompt), CASE_TIMEOUT_S)
    except TimeoutError:
        out = Outcome(error=f"Timed out after {CASE_TIMEOUT_S} s.")
    except Exception as e:
        out = Outcome(error=f"{type(e).__name__}: {e}"[:2000])
    out.latency_s = round(time.perf_counter() - start, 3)
    return out


async def external_choice(target: Target, user_id: uuid.UUID, workspace_id: uuid.UUID):
    """The external model the target uses (byok.service.Choice), or None for the local model. Raises
    ExternalModelUnavailable when the chosen model cannot be used now."""
    if target.model_id is None:
        return None
    from virelo.byok.service import resolve_model
    from virelo.db import db_session

    async with db_session(user_id) as s:
        return await resolve_model(s, workspace_id, target.model_id, source="evaluation")


async def _run(target: Target, user_id: uuid.UUID, workspace_id: uuid.UUID, prompt: str) -> Outcome:
    if target.type == "knowledge":
        from virelo.db import db_session
        from virelo.knowledge.search import search

        async with db_session(user_id) as s:
            hits = await search(
                s,
                workspace_id,
                prompt,
                collection_ids=target.collection_ids,
                k=target.k,
                use_rerank=target.rerank,
            )
        lines = [
            f"[{i}] {h.citation()} (score {h.score:.3f})\n{h.text.strip()[:1500]}"
            for i, h in enumerate(hits, 1)
        ]
        return Outcome(
            output="\n\n".join(lines) if lines else "(no results)",
            usage={"results": len(hits)},
            trace=[
                {"type": "search", "document": h.document_title, "score": round(h.score, 4)} for h in hits
            ],
        )

    from pydantic_ai import UsageLimits

    from virelo.agents.deps import ChatDeps
    from virelo.config import get_settings

    s = get_settings()
    limits = UsageLimits(request_limit=s.agent_request_limit, tool_calls_limit=s.agent_max_tool_calls)
    # No run_id: nobody can approve a tool call during an evaluation, so calls that need approval are denied
    # (agents/custom.py ask_for_approval) instead of waiting.
    deps = ChatDeps(user_id=str(user_id), workspace_id=str(workspace_id))
    from virelo.byok.errors import ExternalModelUnavailable

    try:
        choice = await external_choice(target, user_id, workspace_id)
    except ExternalModelUnavailable as e:
        return Outcome(error=str(e))
    model_ref, model_usage = (choice.ref, choice.usage_label) if choice else ("", "")
    if target.type == "agent":
        from virelo.agents import custom

        res = await load_agent(user_id, workspace_id, target.agent or "")
        if res.spec is None:
            return Outcome(error=res.error or "The agent is not available.")
        if not model_ref and res.spec.model_error:
            return Outcome(error=res.spec.model_error)
        if not model_ref:
            model_ref, model_usage = res.spec.model, res.spec.model_usage
        custom.apply_spec(deps, res.spec)
        result = await custom.custom_sub_agent.run(
            prompt,
            deps=deps,
            usage_limits=limits,
            model_settings=custom.model_settings_for(res.spec),
            **({"model": model_ref} if model_ref else {}),
        )
    else:
        if target.type == "chat":
            # The workspace's custom agents and departments, as the supervisor sees them in chat.
            deps.roster = await load_roster(user_id, workspace_id)
        result = await _agent_for(target).run(
            prompt, deps=deps, usage_limits=limits, **({"model": model_ref} if model_ref else {})
        )
    u = result.usage
    by_model = dict(deps.model_tokens)
    if model_usage:
        by_model[model_usage] = by_model.get(model_usage, 0) + u.input_tokens + u.output_tokens
    return Outcome(
        output=str(result.output),
        usage={
            "input_tokens": u.input_tokens + deps.sub_input_tokens,
            "output_tokens": u.output_tokens + deps.sub_output_tokens,
            "requests": u.requests + deps.sub_requests,
            "tool_calls": u.tool_calls,
            "delegations": deps.delegations,
            **({"by_model": by_model} if by_model else {}),
        },
        trace=_trace(result.new_messages()),
    )
