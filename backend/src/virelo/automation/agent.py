# SPDX-License-Identifier: AGPL-3.0-or-later
"""The agent automations run as "assistant": the chat agent's instructions and tools, without the live event
stream (nobody is watching a chat), told that it works unattended. Specialists come from agents/specialists.py.
"""

from __future__ import annotations

from pydantic_ai import Agent

from virelo.agents.chat import INSTRUCTIONS
from virelo.agents.common import build_model, make_durability
from virelo.agents.deps import ChatDeps
from virelo.agents.knowledge_tools import search_knowledge
from virelo.agents.specialists import SPECIALIST_AGENTS, delegate
from virelo.agents.tools import ALL_TOOLS
from virelo.config import get_settings
from virelo.research.tools import RESEARCH_TOOLS

UNATTENDED = """
You are running as one step of an automated workflow, not in a live chat: nobody can answer questions.
Do the task with the information given and the tools available, and return only the requested result.
"""

_s = get_settings()

automation_agent: Agent[ChatDeps, str] = Agent(
    build_model(),
    name="virelo_automation",
    deps_type=ChatDeps,
    instructions=INSTRUCTIONS + UNATTENDED,
    tools=[*ALL_TOOLS, *RESEARCH_TOOLS, search_knowledge, delegate],
    capabilities=[make_durability()],
    model_settings={"max_tokens": _s.agent_max_output_tokens, "temperature": 0.4},
)

AGENTS: dict[str, Agent[ChatDeps, str]] = {"assistant": automation_agent, **SPECIALIST_AGENTS}
