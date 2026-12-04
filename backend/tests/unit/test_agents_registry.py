# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tool registry, agent configuration validation, the http_request guards and the draft job's output cleaning."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from virelo.agents import http_tool, registry
from virelo.agents.config import AgentConfig, check_slug, slugify, to_spec
from virelo.agents.deps import ChatDeps
from virelo.agents.knowledge_tools import search_knowledge
from virelo.jobs.handlers.agents import DraftOut, clean


def test_registry_is_consistent():
    assert len(registry.BY_NAME) == len(registry.TOOLS)
    for t in registry.TOOLS:
        assert t.func.__name__ == t.name  # the model sees the function name
        assert t.risk in ("low", "medium", "high") and t.description
        assert t.default_requires_approval == (t.risk == "high")
    assert registry.BY_NAME["http_request"].risk == "high"
    assert registry.known(["http_request", "nope", "calculate", "calculate"]) == ["calculate", "http_request"]


def test_config_validation():
    cfg = AgentConfig(tools=["http_request", "calculate"], approval_tools=["http_request"])
    assert cfg.tools == ["calculate", "http_request"]
    with pytest.raises(ValidationError, match="unknown tool"):
        AgentConfig(tools=["shell"])
    with pytest.raises(ValidationError, match="subset"):
        AgentConfig(tools=["calculate"], approval_tools=["http_request"])
    with pytest.raises(ValidationError):
        AgentConfig(temperature=3)
    c = uuid.uuid4()
    assert AgentConfig(knowledge_collection_ids=[c, c]).knowledge_collection_ids == [c]
    assert AgentConfig().knowledge_collection_ids is None
    # approval_tools not stated: high-risk tools wait for approval; stated (even empty): as given
    assert AgentConfig(tools=["http_request", "calculate"]).approval_tools == ["http_request"]
    assert AgentConfig(tools=["http_request"], approval_tools=[]).approval_tools == []
    stored = AgentConfig(tools=["http_request"], approval_tools=[]).model_dump(mode="json")
    assert AgentConfig.model_validate(stored).approval_tools == []


def test_slugs():
    assert slugify("Ops Helper #1!") == "ops-helper-1"
    assert slugify("   ") == "agent"
    assert check_slug("ops-helper") is None
    assert "reserved" in check_slug("researcher")
    assert check_slug("Bad Slug") is not None and check_slug("-x") is not None


def test_to_spec_is_defensive():
    s = to_spec(
        agent_id=uuid.uuid4(),
        key="k",
        name="K",
        version=2,
        config={"tools": ["calculate", "gone"], "approval_tools": ["gone", "calculate"], "max_tokens": 10**9},
    )
    assert s.tools == ["calculate"] and s.approval_tools == ["calculate"]
    assert 64 <= s.max_tokens <= 4096 and s.knowledge_ids is None


def test_draft_is_cleaned():
    out = clean(
        DraftOut(
            name="  Release   notes bot ",
            description="Writes notes.",
            instructions="Do it.",
            tools=["http_request", "web_search", "format_disk"],
            temperature=7,
        )
    )
    assert out["name"] == "Release notes bot"
    assert out["tools"] == ["web_search", "http_request"] and out["approval_tools"] == ["http_request"]
    assert out["temperature"] == 1.5


# ---------------------------------------------------------------------------- http_request


async def test_http_request_refuses_private_and_bad_urls():
    assert "Only absolute http" in await http_tool.http_request("file:///etc/passwd")
    out = await http_tool.http_request("http://127.0.0.1:8000/api/admin", method="POST")
    assert "private or internal" in out
    out = await http_tool.http_request("http://169.254.169.254/latest/meta-data/")
    assert "private or internal" in out
    assert "either json_body or text_body" in await http_tool.http_request(
        "https://example.com", json_body={}, text_body="x"
    )


def test_header_cleaning():
    h = http_tool._clean_headers(
        {
            "Host": "evil",
            "Cookie": "a=b",
            "X-Forwarded-For": "1.2.3.4",
            "Accept": "application/json",
            "X\nY": "z",
        }
    )
    assert h == {"Accept": "application/json"}


async def test_http_request_sends_and_does_not_follow_redirects(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path == "/moved":
            return httpx.Response(302, headers={"location": "http://10.0.0.1/internal"})
        return httpx.Response(201, json={"ok": True, "echo": json.loads(req.content)})

    async def public(host):
        return ["93.184.215.14"]

    monkeypatch.setattr(http_tool, "_resolve_public", public)
    monkeypatch.setattr(http_tool, "_public_transport", lambda: httpx.MockTransport(handler))
    out = await http_tool.http_request(
        "https://api.example.com/items", method="POST", json_body={"name": "x"}, headers={"Cookie": "no"}
    )
    assert "Status: 201" in out and '"echo":{"name":"x"}' in out.replace(" ", "")
    assert seen[0].method == "POST" and "cookie" not in seen[0].headers
    assert seen[0].headers["content-type"] == "application/json"
    out = await http_tool.http_request("https://api.example.com/moved", method="DELETE")
    assert "Status: 302" in out and "not followed" in out and len(seen) == 2


# ---------------------------------------------------------------------------- knowledge restriction


async def test_agent_without_collections_cannot_search():
    ctx = SimpleNamespace(
        deps=ChatDeps(user_id=str(uuid.uuid4()), workspace_id=str(uuid.uuid4()), knowledge_ids=[])
    )
    out = await search_knowledge(ctx, "anything")
    assert "no knowledge collections assigned" in out
