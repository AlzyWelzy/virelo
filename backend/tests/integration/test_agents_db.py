# SPDX-License-Identifier: AGPL-3.0-or-later
"""The agents API and activities against a real Postgres with the migrations applied (row-level security on).

No Temporal, model or Valkey: the app runs in-process (ASGI), sessions are inserted directly, and the one call
into Temporal (resuming a run after an approval) is captured. Skipped unless a database is configured:

    VIRELO_TEST_DATABASE_URL=postgresql+psycopg://virelo_app:...@host:port/virelo \
    VIRELO_TEST_DATABASE_OWNER_URL=postgresql+psycopg://virelo:...@host:port/virelo \
    uv run pytest tests/integration/test_agents_db.py
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import create_engine, text

APP_URL = os.environ.get("VIRELO_TEST_DATABASE_URL")
OWNER_URL = os.environ.get("VIRELO_TEST_DATABASE_OWNER_URL")
pytestmark = pytest.mark.skipif(not (APP_URL and OWNER_URL), reason="no test database configured")
ORIGIN = "http://localhost:8080"


@pytest.fixture(scope="module")
def env():
    os.environ["VIRELO_DATABASE_URL"] = APP_URL or ""
    os.environ["VIRELO_DATABASE_OWNER_URL"] = OWNER_URL or ""
    os.environ["VIRELO_PUBLIC_URL"] = ORIGIN
    from virelo import db
    from virelo.config import get_settings

    get_settings.cache_clear()
    db.engine.cache_clear()
    db._sessionmaker.cache_clear()
    owner = create_engine(OWNER_URL)
    yield owner
    with owner.begin() as c:
        c.execute(text("delete from workspaces where name like 'itest-%'"))
        c.execute(text("delete from users where email like 'itest-%'"))
    owner.dispose()


def make_user(owner, name: str, ws_name: str | None = None) -> tuple[str, str, str | None]:
    from virelo.security.tokens import new_token, token_hash

    uid, token = uuid.uuid4(), new_token()
    with owner.begin() as c:
        c.execute(
            text("""insert into users (id, email, name, status, is_superadmin, totp_enabled, quotas, signup_note)
                    values (:id, :e, :n, 'active', false, false, '{}', '')"""),
            {"id": uid, "e": f"itest-{name}-{uid.hex[:6]}@example.com", "n": name},
        )
        c.execute(
            text(
                "insert into sessions (id, user_id, expires_at, mfa_verified, password_verified, ip, user_agent) values (:h, :u, :x, true, true, '', '')"
            ),
            {"h": token_hash(token), "u": uid, "x": datetime.now(UTC) + timedelta(days=1)},
        )
        ws = None
        if ws_name:
            ws = uuid.uuid4()
            c.execute(
                text("insert into workspaces (id, name, created_by, settings) values (:w, :n, :u, '{}')"),
                {"w": ws, "n": f"itest-{ws_name}", "u": uid},
            )
            c.execute(
                text("insert into workspace_members (workspace_id, user_id, role) values (:w, :u, 'owner')"),
                {"w": ws, "u": uid},
            )
    return str(uid), token, str(ws) if ws else None


def client(token: str) -> httpx.AsyncClient:
    from virelo.api.app import create_app

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()),
        base_url="http://test",
        cookies={"virelo_session": token},
        headers={"Origin": ORIGIN},
    )


async def test_agents_api_and_isolation(env, monkeypatch):
    owner = env
    alice_id, alice_tok, ws = make_user(owner, "alice", "alice-ws")
    bob_id, bob_tok, bob_ws = make_user(owner, "bob", "bob-ws")
    carol_id, carol_tok, _ = make_user(owner, "carol")
    with owner.begin() as c:
        c.execute(
            text("insert into workspace_members (workspace_id, user_id, role) values (:w, :u, 'viewer')"),
            {"w": ws, "u": carol_id},
        )
        col = uuid.uuid4()
        c.execute(
            text(
                "insert into knowledge_collections (id, workspace_id, name, description) values (:c,:w,'K','')"
            ),
            {"c": col, "w": ws},
        )
    alice, bob, carol = client(alice_tok), client(bob_tok), client(carol_tok)

    # --- registry
    tools = (await alice.get("/api/agent-tools")).json()
    names = {t["name"]: t for t in tools}
    assert names["http_request"]["risk"] == "high" and names["http_request"]["default_requires_approval"]
    assert names["calculate"]["risk"] == "low"

    # --- create, validate
    body = {
        "name": "Ops helper",
        "avatar": "🛠",
        "color": "#14a89a",
        "config": {
            "description": "Calls the status API",
            "instructions": "Be careful.",
            "tools": ["http_request", "calculate"],
            "approval_tools": ["http_request"],
            "knowledge_collection_ids": [str(col)],
            "temperature": 0.2,
            "max_tokens": 1024,
        },
    }
    r = await alice.post(f"/api/workspaces/{ws}/agents", json=body)
    assert r.status_code == 201, r.text
    agent = r.json()
    assert agent["slug"] == "ops-helper" and agent["current_version"] == 1
    assert agent["config"]["tools"] == ["calculate", "http_request"]  # registry order
    aid = agent["id"]
    bad = {**body, "config": {**body["config"], "tools": ["rm_rf"]}}
    assert (await alice.post(f"/api/workspaces/{ws}/agents", json=bad)).status_code == 422
    bad = {**body, "config": {**body["config"], "approval_tools": ["browse"]}}
    assert (await alice.post(f"/api/workspaces/{ws}/agents", json=bad)).status_code == 422
    assert (
        await alice.post(f"/api/workspaces/{ws}/agents", json={**body, "slug": "researcher"})
    ).status_code == 422
    assert (
        await alice.post(f"/api/workspaces/{ws}/agents", json={**body, "slug": "ops-helper"})
    ).status_code == 409
    other_col = {**body, "config": {**body["config"], "knowledge_collection_ids": [str(uuid.uuid4())]}}
    assert (await alice.post(f"/api/workspaces/{ws}/agents", json=other_col)).status_code == 422
    # a second agent with the same name gets a fresh handle
    r = await alice.post(f"/api/workspaces/{ws}/agents", json={"name": "Ops helper"})
    assert r.status_code == 201 and r.json()["slug"] == "ops-helper-2"
    writer_id = r.json()["id"]

    # --- versions and rollback
    cfg2 = {**body["config"], "instructions": "Be very careful.", "approval_tools": []}
    r = await alice.patch(f"/api/agents/{aid}", json={"config": cfg2, "note": "no approvals"})
    assert r.status_code == 200 and r.json()["current_version"] == 2
    r = await alice.patch(f"/api/agents/{aid}", json={"config": cfg2})  # unchanged config: no new version
    assert r.json()["current_version"] == 2
    r = await alice.patch(f"/api/agents/{aid}", json={"enabled": False})
    assert r.json()["enabled"] is False and r.json()["current_version"] == 2
    versions = (await alice.get(f"/api/agents/{aid}/versions")).json()
    assert [v["version"] for v in versions] == [2, 1] and versions[0]["note"] == "no approvals"
    r = await alice.post(f"/api/agents/{aid}/rollback", json={"version": 1})
    assert r.status_code == 200, r.text
    assert r.json()["current_version"] == 3 and r.json()["config"]["approval_tools"] == ["http_request"]
    assert (await alice.post(f"/api/agents/{aid}/rollback", json={"version": 3})).status_code == 409
    assert (await alice.post(f"/api/agents/{aid}/rollback", json={"version": 9})).status_code == 404
    await alice.patch(f"/api/agents/{aid}", json={"enabled": True})
    clone = (await alice.post(f"/api/agents/{aid}/clone", json={})).json()
    assert clone["slug"] == "ops-helper-copy" and clone["config"]["instructions"] == "Be careful."

    # --- departments
    r = await alice.post(
        f"/api/workspaces/{ws}/departments",
        json={
            "name": "Operations",
            "lead_agent_id": aid,
            "member_ids": [aid, writer_id],
            "description": "ops",
        },
    )
    assert r.status_code == 201, r.text
    dept = r.json()
    assert dept["key"] == "dept:operations" and dept["member_ids"] == [writer_id]  # the lead is not a member
    assert (await alice.delete(f"/api/agents/{aid}")).status_code == 409  # leads a department
    listed = (await alice.get(f"/api/workspaces/{ws}/agents")).json()
    assert {d["role"] for a in listed for d in a["departments"]} == {"lead", "member"}

    # --- activities see the same data, as the user
    from virelo.agents import activities as acts
    from virelo.agents.spec import SpecRequest, TurnAgentsInput

    res = await acts.load_agent_spec(SpecRequest(alice_id, ws, "dept:operations"))
    assert (
        res.spec
        and res.spec.name == "Ops helper"
        and [m["key"] for m in res.spec.members] == ["ops-helper-2"]
    )
    assert res.spec.approval_tools == ["http_request"] and res.spec.knowledge_ids == [str(col)]
    assert (await acts.load_agent_spec(SpecRequest(bob_id, ws, "ops-helper"))).spec is None  # RLS: not his
    await alice.patch(f"/api/agents/{writer_id}", json={"delegable": False})
    res = await acts.load_agent_spec(SpecRequest(alice_id, ws, "ops-helper-2"))
    assert res.spec is None and "may not delegate" in res.error
    res = await acts.load_agent_spec(SpecRequest(alice_id, ws, "ops-helper-2", purpose="member"))
    assert res.spec is not None  # department leads can still assign to it

    # --- conversations bound to an agent
    conv = (await alice.post(f"/api/workspaces/{ws}/conversations", json={})).json()
    assert (await alice.get(f"/api/conversations/{conv['id']}/agent")).json() == {"agent": None}
    r = await alice.put(f"/api/conversations/{conv['id']}/agent", json={"agent_id": aid})
    assert r.status_code == 200 and r.json()["agent"]["id"] == aid
    turn = await acts.load_turn_agents(TurnAgentsInput(str(uuid.uuid4()), alice_id, ws, conv["id"]))
    assert turn.bound and turn.bound.key == "ops-helper" and turn.bound.department == "Operations"
    assert {r["key"] for r in turn.roster} == {"ops-helper", "ops-helper-copy", "dept:operations"}
    await alice.patch(f"/api/agents/{aid}", json={"enabled": False})
    turn = await acts.load_turn_agents(TurnAgentsInput(str(uuid.uuid4()), alice_id, ws, conv["id"]))
    assert turn.bound is None and "disabled" in turn.error
    assert "dept:operations" not in {r["key"] for r in turn.roster}  # its lead is disabled
    await alice.patch(f"/api/agents/{aid}", json={"enabled": True})

    # --- approvals: two calls of one batch; resumed only when both are decided
    run_id = uuid.uuid4()
    with owner.begin() as c:
        c.execute(
            text("""insert into runs (id, workspace_id, conversation_id, kind, status, workflow_id, model,
                    model_messages, usage, error, created_by)
                    values (:r, :w, :c, 'chat', 'running', :wf, 'm', '[]', '{}', '', :u)"""),
            {"r": run_id, "w": ws, "c": conv["id"], "u": alice_id, "wf": f"chat-{run_id}"},
        )
    token = f"chat-{run_id}:{uuid.uuid4().hex}"
    for _ in range(2):  # idempotent on activity retry
        await acts.store_approval_requests(
            user_id=alice_id,
            workspace_id=ws,
            run_id=str(run_id),
            agent_id=aid,
            agent_name="Ops helper",
            token=token,
            calls=[
                ("c1", "http_request", {"url": "https://x.test"}),
                ("c2", "http_request", {"url": "https://y"}),
            ],
            timeout=timedelta(hours=1),
        )
    pending = (await alice.get(f"/api/runs/{run_id}/approvals")).json()
    assert [p["status"] for p in pending] == ["pending", "pending"] and pending[0]["risk"] == "high"
    assert len((await alice.get(f"/api/workspaces/{ws}/approvals")).json()) == 2
    sent: list = []

    async def fake_resolve(client_, tok, payload):
        sent.append((tok, payload))

    async def fake_client():
        return object()

    import pydantic_ai.durable_exec.temporal as pt

    import virelo.temporal_client as tc

    monkeypatch.setattr(pt, "resolve_external_event", fake_resolve)
    monkeypatch.setattr(tc, "get_client", fake_client)
    by_call = {p["tool_call_id"]: p["id"] for p in pending}
    assert (
        await bob.post(f"/api/approvals/{by_call['c1']}", json={"decision": "approve"})
    ).status_code == 404
    assert (
        await carol.post(f"/api/approvals/{by_call['c1']}", json={"decision": "approve"})
    ).status_code == 403
    r = await alice.post(f"/api/approvals/{by_call['c1']}", json={"decision": "approve"})
    assert r.status_code == 200 and r.json()["resumed"] is False and not sent
    r = await alice.post(f"/api/approvals/{by_call['c2']}", json={"decision": "deny", "note": "wrong host"})
    assert r.status_code == 200 and r.json()["resumed"] is True
    ((tok, payload),) = sent
    assert (
        tok == token and payload.approvals["c1"] is True and "wrong host" in payload.approvals["c2"].message
    )
    assert (
        await alice.post(f"/api/approvals/{by_call['c2']}", json={"decision": "approve"})
    ).status_code == 409
    r = await alice.post(
        f"/api/approvals/{by_call['c2']}", json={"decision": "deny"}
    )  # same decision: re-sent
    assert r.status_code == 200 and len(sent) == 2
    # a token that names another workflow is never signalled, whoever decides
    await acts.store_approval_requests(
        user_id=alice_id,
        workspace_id=ws,
        run_id=str(run_id),
        agent_id=aid,
        agent_name="Ops helper",
        token=f"chat-{uuid.uuid4()}:{uuid.uuid4().hex}",
        calls=[("c3", "http_request", {"url": "https://z.test"})],
        timeout=timedelta(hours=1),
    )
    stray = next(
        p for p in (await alice.get(f"/api/runs/{run_id}/approvals")).json() if p["tool_call_id"] == "c3"
    )
    r = await alice.post(f"/api/approvals/{stray['id']}", json={"decision": "approve"})
    assert r.status_code == 409 and len(sent) == 2

    # --- workforce dashboard
    from virelo.agents.spec import InvocationRecord

    for status, ms in (("succeeded", 100), ("succeeded", 300), ("failed", 50)):
        await acts.record_invocation(
            InvocationRecord(
                workspace_id=ws,
                user_id=alice_id,
                agent_key="ops-helper",
                agent_id=aid,
                agent_name="Ops helper",
                agent_version=3,
                mode="delegation",
                status=status,
                run_id=str(run_id),
                latency_ms=ms,
                input_tokens=10,
                output_tokens=5,
                error="boom" if status == "failed" else "",
            )
        )
    await acts.record_invocation(
        InvocationRecord(
            workspace_id=ws,
            user_id=alice_id,
            agent_key="supervisor",
            mode="chat",
            status="succeeded",
            run_id=str(run_id),
            end_of_turn=True,
        )
    )
    assert all(p["status"] != "pending" for p in (await alice.get(f"/api/runs/{run_id}/approvals")).json())
    wf = (await alice.get(f"/api/workspaces/{ws}/workforce")).json()
    row = next(a for a in wf["agents"] if a["agent_id"] == aid)
    assert (row["runs"], row["succeeded"], row["failed"], row["delegations"]) == (3, 2, 1, 3)
    assert row["avg_latency_ms"] == 200 and abs(row["success_rate"] - 2 / 3) < 1e-9
    assert row["input_tokens"] == 30
    assert any(a["key"] == "supervisor" and a["kind"] == "builtin" for a in wf["agents"])
    assert any(a["key"] == "ops-helper-copy" and a["runs"] == 0 for a in wf["agents"])  # idle agents listed
    assert (
        wf["recent_failures"][0]["error"] == "boom"
        and wf["recent_failures"][0]["conversation_id"] == conv["id"]
    )
    assert wf["totals"]["runs"] == 4 and wf["daily"]
    inv = (await alice.get(f"/api/agents/{aid}/invocations")).json()
    assert len(inv) == 3 and inv[0]["conversation_id"] == conv["id"]

    # --- isolation: bob gets 404 for everything of alice's, and cannot cross-link
    for path in (
        f"/api/workspaces/{ws}/agents",
        f"/api/agents/{aid}",
        f"/api/agents/{aid}/versions",
        f"/api/agents/{aid}/versions/1",
        f"/api/agents/{aid}/invocations",
        f"/api/workspaces/{ws}/departments",
        f"/api/departments/{dept['id']}",
        f"/api/workspaces/{ws}/workforce",
        f"/api/workspaces/{ws}/approvals",
        f"/api/runs/{run_id}/approvals",
        f"/api/conversations/{conv['id']}/agent",
    ):
        assert (await bob.get(path)).status_code == 404, path
    assert (await bob.patch(f"/api/agents/{aid}", json={"name": "pwned"})).status_code == 404
    assert (await bob.delete(f"/api/agents/{aid}")).status_code == 404
    assert (await bob.post(f"/api/agents/{aid}/rollback", json={"version": 1})).status_code == 404
    assert (await bob.post(f"/api/agents/{aid}/clone", json={})).status_code == 404
    assert (await bob.patch(f"/api/departments/{dept['id']}", json={"name": "x"})).status_code == 404
    assert (
        await bob.put(f"/api/conversations/{conv['id']}/agent", json={"agent_id": None})
    ).status_code == 404
    bob_conv = (await bob.post(f"/api/workspaces/{bob_ws}/conversations", json={})).json()
    assert (
        await bob.put(f"/api/conversations/{bob_conv['id']}/agent", json={"agent_id": aid})
    ).status_code == 404
    r = await bob.post(f"/api/workspaces/{bob_ws}/departments", json={"name": "Steal", "lead_agent_id": aid})
    assert r.status_code == 422
    assert (await bob.post(f"/api/workspaces/{ws}/agents", json={"name": "x"})).status_code == 404
    # cross-site request with alice's cookie
    evil = client(alice_tok)
    evil.headers["Origin"] = "https://evil.example"
    assert (await evil.post(f"/api/workspaces/{ws}/agents", json={"name": "x"})).status_code == 403

    # --- viewer: read-only
    assert (await carol.get(f"/api/agents/{aid}")).status_code == 200
    assert (await carol.patch(f"/api/agents/{aid}", json={"name": "x"})).status_code == 403
    assert (await carol.post(f"/api/workspaces/{ws}/agents", json={"name": "x"})).status_code == 403
    assert (
        await carol.put(f"/api/conversations/{conv['id']}/agent", json={"agent_id": None})
    ).status_code == 403

    # --- audit trail
    with owner.begin() as c:
        actions = {
            r[0] for r in c.execute(text("select action from audit_log where workspace_id = :w"), {"w": ws})
        }
    assert {
        "agent.create",
        "agent.update",
        "agent.rollback",
        "agent.clone",
        "department.create",
        "conversation.agent_bind",
        "agent.tool_approval",
    } <= actions

    # --- deleting the department frees the lead for deletion
    assert (await alice.delete(f"/api/departments/{dept['id']}")).status_code == 204
    assert (await alice.delete(f"/api/agents/{aid}")).status_code == 204
    assert (await alice.get(f"/api/conversations/{conv['id']}/agent")).json() == {"agent": None}
