# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-run dependencies handed to agent tools. Serialisable, because tools run as Temporal activities."""

from __future__ import annotations

from dataclasses import dataclass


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
    # Code project attached to the conversation (coding tools work on it); empty when none.
    project_id: str = ""
    project_name: str = ""
