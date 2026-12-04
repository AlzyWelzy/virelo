# SPDX-License-Identifier: AGPL-3.0-or-later
"""Delegation limits, enforced in code (decision D-31): a prompt cannot change them.

Worst case for one turn: the supervisor's own per-turn limits, plus MAX_DELEGATIONS sub-runs with SUB_REQUESTS
model requests and SUB_TOOL_CALLS tool calls each; a department lead adds at most MAX_ASSIGNMENTS member runs
with the same budget each. Depth is at most 2 (supervisor -> department lead -> member), and the agent at the
deepest level never has a delegation tool, so loops are impossible.
"""

from __future__ import annotations

MAX_DELEGATIONS = 4  # supervisor -> specialist, custom agent or department, per turn
MAX_ASSIGNMENTS = 3  # department lead -> member, per department task
MAX_DEPTH = 2
SUB_REQUESTS = 12  # model requests per delegated run
SUB_TOOL_CALLS = 16  # tool calls per delegated run
MAX_ROSTER = 30  # custom agents and departments offered to the supervisor
