# SPDX-License-Identifier: AGPL-3.0-or-later
"""The MCP endpoint: tool catalogue, API-key gate, error mapping and that tools act as the key's user."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from mcp import Client

from virelo.api import mcp_server

USER = SimpleNamespace(id=uuid.uuid4(), is_superadmin=False, quotas={})
PRINCIPAL = SimpleNamespace(user=USER, session=None, via_api_key=True)
WS = uuid.uuid4()


@pytest.fixture
def as_user(monkeypatch):
    async def principal(ctx):
        return PRINCIPAL

    async def workspace(p, workspace_id):
        assert p is PRINCIPAL
        if workspace_id and workspace_id != str(WS):
            raise HTTPException(404, "Workspace not found")
        return WS

    monkeypatch.setattr(mcp_server, "_principal", principal)
    monkeypatch.setattr(mcp_server, "_workspace", workspace)


async def test_tool_catalogue():
    async with Client(mcp_server.build_server()) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    for name in ("search_knowledge", "list_assets", "get_asset_text", "chat", "submit_job", "job_status"):
        assert name in tools, name
        assert tools[name].description
    assert tools["search_knowledge"].input_schema["required"] == ["query"]
    assert tools["job_status"].input_schema["required"] == ["job_id"]
    # The injected MCP context is not part of any tool's schema.
    assert all("ctx" not in t.input_schema.get("properties", {}) for t in tools.values())


async def test_unauthenticated_tool_call_is_an_error():
    async with Client(mcp_server.build_server()) as c:
        r = await c.call_tool("list_workspaces", {})
    assert r.is_error and "API key" in r.content[0].text


async def test_submit_job_runs_as_the_key_user(as_user, monkeypatch):
    from virelo.api.routers import jobs

    seen = {}

    async def fake_submit(ws_id, body, p):
        seen.update(ws=ws_id, kind=body.kind, input=body.input, priority=body.priority, p=p)
        return {"id": "job-1", "status": "queued", "kind": body.kind}

    monkeypatch.setattr(jobs, "submit", fake_submit)
    async with Client(mcp_server.build_server()) as c:
        r = await c.call_tool(
            "submit_job", {"kind": "knowledge.ingest", "input": {"document_id": "d"}, "priority": 9}
        )
    assert not r.is_error, r.content
    assert r.structured_content == {"id": "job-1", "status": "queued", "kind": "knowledge.ingest"}
    assert seen == {
        "ws": WS,
        "kind": "knowledge.ingest",
        "input": {"document_id": "d"},
        "priority": 5,
        "p": PRINCIPAL,
    }


async def test_api_errors_become_tool_errors(as_user, monkeypatch):
    from virelo.api.routers import jobs

    async def not_found(job_id, p):
        raise HTTPException(404, "Not found")

    async def quota(ws_id, body, p):
        raise HTTPException(429, {"code": "quota", "message": "Daily allowance used up"})

    monkeypatch.setattr(jobs, "get_job", not_found)
    monkeypatch.setattr(jobs, "submit", quota)
    async with Client(mcp_server.build_server()) as c:
        r = await c.call_tool("job_status", {"job_id": str(uuid.uuid4())})
        assert r.is_error and "Not found" in r.content[0].text
        r = await c.call_tool("job_status", {"job_id": "not-a-uuid"})
        assert r.is_error and "job_id must be a UUID" in r.content[0].text
        r = await c.call_tool("submit_job", {"kind": "x"})
        assert r.is_error and "Daily allowance used up" in r.content[0].text
        r = await c.call_tool("list_assets", {"workspace_id": str(uuid.uuid4())})
        assert r.is_error and "Workspace not found" in r.content[0].text


async def test_search_knowledge_passes_scope(as_user, monkeypatch):
    from virelo.api.routers import knowledge

    seen = {}

    async def fake_search(ws_id, body, p):
        seen.update(ws=ws_id, q=body.query, k=body.k, cols=body.collection_ids, p=p)
        return {"query": body.query, "results": [{"text": "Quillfeather 1987", "citation": "Fleet"}]}

    monkeypatch.setattr(knowledge, "search_endpoint", fake_search)
    col = uuid.uuid4()
    async with Client(mcp_server.build_server()) as c:
        r = await c.call_tool("search_knowledge", {"query": "ship", "k": 500, "collection_ids": [str(col)]})
    assert not r.is_error
    assert r.structured_content["workspace_id"] == str(WS)
    assert r.structured_content["results"][0]["citation"] == "Fleet"
    assert seen == {"ws": WS, "q": "ship", "k": 50, "cols": [col], "p": PRINCIPAL}


# ---------------------------------------------------------------------------- the HTTP gate


async def _inner(scope, receive, send):
    p = scope["state"][mcp_server.STATE_KEY]
    body = json.dumps({"user": str(p.user.id)}).encode()
    await send(
        {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]}
    )
    await send({"type": "http.response.body", "body": body})


def _gate_client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_server.ApiKeyAuth(_inner)), base_url="http://t"
    )


async def test_gate_requires_api_key(monkeypatch):
    async def never(request):
        raise AssertionError("must not look up a principal without a key")

    monkeypatch.setattr(mcp_server, "load_principal", never)
    async with _gate_client() as c:
        r = await c.post("/api/mcp", json={})
        assert r.status_code == 401 and "API key" in r.json()["detail"]
        assert r.headers["www-authenticate"].startswith("Bearer")
        # A session cookie is not enough: browsers must not be able to drive the endpoint.
        r = await c.post("/api/mcp", json={}, headers={"Cookie": "virelo_session=abc"})
        assert r.status_code == 401


async def test_gate_rejects_unknown_key(monkeypatch):
    async def none(request):
        return None

    monkeypatch.setattr(mcp_server, "load_principal", none)
    async with _gate_client() as c:
        r = await c.post("/api/mcp", json={}, headers={"Authorization": "Bearer vk_revoked"})
    assert r.status_code == 401 and "not valid" in r.json()["detail"]


async def test_gate_passes_principal_and_rate_limits(monkeypatch):
    async def ok(request):
        return PRINCIPAL

    calls = []

    async def limiter(key, limit, window):
        calls.append(key)
        if len(calls) > 1:
            raise HTTPException(429, "Too many attempts. Try again shortly.")

    monkeypatch.setattr(mcp_server, "load_principal", ok)
    monkeypatch.setattr(mcp_server, "rate_limit", limiter)
    async with _gate_client() as c:
        r = await c.post("/api/mcp", json={}, headers={"Authorization": "Bearer vk_good"})
        assert r.status_code == 200 and r.json() == {"user": str(USER.id)}
        r = await c.post("/api/mcp", json={}, headers={"Authorization": "Bearer vk_good"})
        assert r.status_code == 429
    assert calls == [f"mcp:{USER.id}"] * 2


def test_mount_registers_route_and_lifespan():
    from fastapi import FastAPI

    app = FastAPI()
    before = app.router.lifespan_context
    mcp_server.mount(app)
    assert any(getattr(r, "path", None) == "/api/mcp" for r in app.router.routes)
    assert app.router.lifespan_context is not before


async def _rpc(c: httpx.AsyncClient, method: str, params: dict, headers: dict) -> dict:
    r = await c.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        headers={"Accept": "application/json, text/event-stream", **headers},
    )
    assert r.status_code == 200, r.text
    if r.headers["content-type"].startswith("text/event-stream"):
        data = [line[6:] for line in r.text.splitlines() if line.startswith("data: ")]
        return json.loads(data[-1])
    return r.json()


async def test_full_stack_tool_call_acts_as_the_key_user(monkeypatch):
    """Through the mounted app: the gate puts the key's principal in scope and the tool receives exactly it."""
    from fastapi import FastAPI

    from virelo.api.deps import Principal
    from virelo.api.routers import workspaces

    principal = Principal(user=USER, session=None, via_api_key=True)  # type: ignore[arg-type]

    async def load(request):
        return principal if request.headers.get("authorization") == "Bearer vk_good" else None

    async def no_limit(*a):
        return None

    seen = []

    async def fake_list(p):
        seen.append(p)
        return [{"id": str(WS), "name": "Mine", "role": "owner"}]

    monkeypatch.setattr(mcp_server, "load_principal", load)
    monkeypatch.setattr(mcp_server, "rate_limit", no_limit)
    monkeypatch.setattr(workspaces, "list_workspaces", fake_list)

    app = FastAPI()
    mcp_server.mount(app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
    ):
        r = await c.post("/api/mcp", json={}, headers={"Cookie": "virelo_session=abc"})
        assert r.status_code == 401
        r = await c.post("/api/mcp", json={}, headers={"Authorization": "Bearer vk_bad"})
        assert r.status_code == 401
        auth = {"Authorization": "Bearer vk_good"}
        init = await _rpc(
            c,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
            auth,
        )
        assert init["result"]["serverInfo"]["name"] == "Virelo"
        res = await _rpc(c, "tools/call", {"name": "list_workspaces", "arguments": {}}, auth)
    assert not res["result"].get("isError"), res
    assert seen == [principal]
    assert str(WS) in json.dumps(res["result"])


async def test_principal_must_come_from_an_api_key():
    """A principal from a browser session (not an API key) is refused even if it somehow reached a tool."""
    from virelo.api.deps import Principal

    cookie_principal = Principal(user=USER, session=None, via_api_key=False)  # type: ignore[arg-type]
    ctx = SimpleNamespace(
        request_context=SimpleNamespace(
            request=SimpleNamespace(scope={"state": {mcp_server.STATE_KEY: cookie_principal}})
        )
    )
    with pytest.raises(Exception, match="API key"):
        await mcp_server._principal(ctx)  # type: ignore[arg-type]
    ctx.request_context.request = None
    with pytest.raises(Exception, match="API key"):
        await mcp_server._principal(ctx)  # type: ignore[arg-type]


async def test_unexpected_errors_are_not_leaked(as_user, monkeypatch):
    from virelo.api.routers import jobs

    async def broken(job_id, p):
        raise RuntimeError("password=hunter2 at postgres:5432")

    monkeypatch.setattr(jobs, "get_job", broken)
    async with Client(mcp_server.build_server()) as c:
        r = await c.call_tool("job_status", {"job_id": str(uuid.uuid4())})
    assert r.is_error and "hunter2" not in r.content[0].text and "Internal error" in r.content[0].text
