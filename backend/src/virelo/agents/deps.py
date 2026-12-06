# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-run dependencies handed to agent tools. Serialisable, because tools run as Temporal activities.

Every field added after the first release has a default, so payloads recorded by older workers still load.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ChatDeps:
    user_id: str
    workspace_id: str
    # Delegation bookkeeping for the supervisor (lives in workflow memory for the duration of one turn).
    delegations: int = 0
    depth: int = 0
    # Usage of specialist runs, which have their own budgets and so are not part of the turn's usage counter.
    sub_requests: int = 0
    sub_input_tokens: int = 0
    sub_output_tokens: int = 0
    # --- custom agents (agents/custom.py). Empty for the supervisor and the built-in specialists.
    run_id: str = ""
    agent_id: str = ""
    agent_key: str = ""
    agent_name: str = ""
    agent_version: int = 0
    instructions: str = ""
    # Tools this agent may see and call, and those of them whose calls wait for a person's approval.
    allowed_tools: list[str] = field(default_factory=list)
    approval_tools: list[str] = field(default_factory=list)
    # Knowledge collections search_knowledge may search: None = every collection in the workspace.
    knowledge_ids: list[str] | None = None
    # Delegation targets the supervisor may use this turn (enabled custom agents and departments):
    # [{"key", "kind", "name", "about"}]. Loaded by an activity, so it is part of the workflow's history.
    roster: list[dict[str, str]] = field(default_factory=list)
    # For a department lead: the members it may assign work to, and how many assignments it made.
    members: list[dict[str, str]] = field(default_factory=list)
    assignments: int = 0
    # Code project attached to the conversation (coding tools work on it); empty when none.
    project_id: str = ""
    project_name: str = ""
    # Coding session (services/coding_sessions.py): the tools work in its worktree instead of the checkout.
    session_id: str = ""
    # Tokens used by sub-runs on external models, by usage label (`ext:<kind>:<model>`), so usage records name
    # the model that actually answered (docs/EXTERNAL_PROVIDERS.md). Sub-runs on the local model are not listed.
    model_tokens: dict[str, int] = field(default_factory=dict)
