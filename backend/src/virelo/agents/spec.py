# SPDX-License-Identifier: AGPL-3.0-or-later
"""Serialisable descriptions of custom agents, passed between activities and workflow code.

Activities load them from the database (as the user, so row-level security applies); the workflow records
them in its history, so a replay builds exactly the same agent run.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Delegation keys of built-in agents; custom agents may not use them as slugs.
BUILTIN_KEYS = frozenset(
    {"supervisor", "researcher", "analyst", "writer", "knowledge", "planner", "reviewer", "custom"}
)
DEPT_PREFIX = "dept:"


@dataclass
class AgentSpec:
    id: str
    key: str  # slug, or dept:<slug> when run as a department lead
    name: str
    version: int
    description: str = ""
    instructions: str = ""
    tools: list[str] = field(default_factory=list)
    approval_tools: list[str] = field(default_factory=list)
    knowledge_ids: list[str] | None = None
    temperature: float = 0.4
    max_tokens: int = 0
    # Department members the agent may assign work to (only when it runs as a department's lead).
    members: list[dict[str, str]] = field(default_factory=list)
    department: str = ""
    # The workspace's external model the agent is configured with (docs/EXTERNAL_PROVIDERS.md): its model ref
    # and usage label, resolved by the activity that loaded the spec. Empty: the local model. `model_error`
    # says why a configured external model cannot be used now (the agent then refuses instead of falling back).
    model: str = ""
    model_usage: str = ""
    model_error: str = ""


@dataclass
class SpecRequest:
    user_id: str
    workspace_id: str
    key: str
    purpose: str = "delegation"  # delegation (from the supervisor) | member (from a department lead)


@dataclass
class SpecResult:
    spec: AgentSpec | None = None
    error: str = ""


@dataclass
class TurnAgentsInput:
    run_id: str
    user_id: str
    workspace_id: str
    conversation_id: str


@dataclass
class TurnAgents:
    bound: AgentSpec | None = None
    roster: list[dict[str, str]] = field(default_factory=list)
    error: str = ""


@dataclass
class InvocationRecord:
    workspace_id: str
    user_id: str
    agent_key: str
    mode: str  # chat | delegation | department | assignment
    status: str  # succeeded | failed | cancelled
    agent_id: str = ""
    agent_name: str = ""
    agent_version: int = 0
    run_id: str = ""
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    requests: int = 0
    tool_calls: int = 0
    error: str = ""
    # Set on the record that ends a chat turn: approvals still pending for the run are marked expired.
    end_of_turn: bool = False
