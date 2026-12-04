# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from virelo.agents import specialists
from virelo.agents.deps import ChatDeps


def ctx(**deps):
    return SimpleNamespace(deps=ChatDeps(user_id="u", workspace_id="w", **deps), usage=RunUsage())


@pytest.mark.asyncio
async def test_unknown_specialist():
    out = await specialists._delegate(ctx(), "astrologer", "x")
    assert "Unknown specialist" in out and "researcher" in out


@pytest.mark.asyncio
async def test_specialists_cannot_delegate():
    assert "cannot delegate" in await specialists._delegate(ctx(depth=1), "writer", "x")


@pytest.mark.asyncio
async def test_delegation_limit_and_run():
    c = ctx()
    agent = specialists.SPECIALIST_AGENTS["planner"]
    with agent.override(model=TestModel(custom_output_text="1. do it", call_tools=[])):
        for _ in range(specialists.MAX_DELEGATIONS):
            out = await specialists._delegate(c, "planner", "plan a picnic")
            assert out.startswith("[Planner]") and "1. do it" in out
    assert c.deps.delegations == specialists.MAX_DELEGATIONS
    assert "limit reached" in await specialists._delegate(c, "planner", "again")
    # Specialists have their own budgets; their usage is tallied on the deps, not the turn's counter.
    assert c.usage.requests == 0 and c.deps.sub_requests == specialists.MAX_DELEGATIONS


def test_roster_in_tool_description():
    d = specialists.delegate.description
    assert all(s.name in d for s in specialists.SPECIALISTS)
    assert specialists.delegate.durable is False
