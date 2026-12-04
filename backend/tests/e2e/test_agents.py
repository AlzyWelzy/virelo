# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of custom agents, departments, tool approvals and the workforce dashboard on a live stack.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_agents.py

Uses the real local model, so prompts are explicit about which tool to call. Creates throwaway accounts under
@example.com and removes them afterwards.
"""

from __future__ import annotations

import json
import time

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    client,
    digits,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client, wait_job


def follow_run(c, run_id: str, on_approval=None, timeout: float = 600) -> list[dict]:
    """Read the run's SSE stream to the end. When a tool call waits for approval, call on_approval(approvals)."""
    events: list[dict] = []
    decided: set[str] = set()
    deadline = time.time() + timeout
    while time.time() < deadline:
        with c.stream("GET", f"/api/runs/{run_id}/events", timeout=timeout) as s:
            for line in s.iter_lines():
                if not line.startswith("data: "):
                    continue
                ev = json.loads(line[6:])
                events.append(ev)
                if ev["type"] == "approval_required" and on_approval:
                    pending = [
                        a
                        for a in c.get(f"/api/runs/{run_id}/approvals").json()
                        if a["status"] == "pending" and a["id"] not in decided
                    ]
                    # the row is written by an activity right after the event; poll briefly
                    for _ in range(20):
                        if pending:
                            break
                        time.sleep(0.5)
                        pending = [
                            a
                            for a in c.get(f"/api/runs/{run_id}/approvals").json()
                            if a["status"] == "pending" and a["id"] not in decided
                        ]
                    decided |= {a["id"] for a in pending}
                    on_approval(pending)
                if ev["type"] == "done":
                    return events
    raise AssertionError(f"run {run_id} did not finish: {events[-5:]}")


def send(c, conv_id: str, text: str) -> str:
    r = c.post(f"/api/conversations/{conv_id}/messages", json={"content": text})
    assert r.status_code == 201, r.text
    return r.json()["run"]["id"]


def test_agents_flow(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    tools = {t["name"]: t for t in alice.get("/api/agent-tools").json()}
    assert tools["http_request"]["risk"] == "high" and tools["calculate"]["risk"] == "low"

    # --- an agent whose calculator calls need approval
    r = alice.post(
        f"/api/workspaces/{ws}/agents",
        json={
            "name": "Careful calculator",
            "avatar": "🧮",
            "config": {
                "description": "Does exact arithmetic, but only with the user's approval.",
                "instructions": "Always use the calculate tool for arithmetic. Reply with the number only.",
                "tools": ["calculate"],
                "approval_tools": ["calculate"],
                "temperature": 0.1,
            },
        },
    )
    assert r.status_code == 201, r.text
    calc = r.json()
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    assert (
        alice.put(f"/api/conversations/{conv['id']}/agent", json={"agent_id": calc["id"]}).status_code == 200
    )

    run_id = send(alice, conv["id"], "Use the calculate tool to compute 1234 * 5678.")
    approved_run = run_id
    seen: list[dict] = []

    def approve(pending):
        seen.extend(pending)
        for a in pending:
            assert a["tool_name"] == "calculate" and a["agent_name"] == "Careful calculator"
            assert bob.post(f"/api/approvals/{a['id']}", json={"decision": "approve"}).status_code == 404
            r = alice.post(f"/api/approvals/{a['id']}", json={"decision": "approve"})
            assert r.status_code == 200, r.text

    events = follow_run(alice, run_id, on_approval=approve)
    assert seen, f"no approval was requested: {[e['type'] for e in events]}"
    done = events[-1]
    assert done["run"]["status"] == "succeeded", done
    msgs = alice.get(f"/api/conversations/{conv['id']}").json()["messages"]
    assert "7006652" in digits(msgs[-1]["content"]), msgs[-1]
    assert all(a["status"] == "approved" for a in alice.get(f"/api/runs/{run_id}/approvals").json())

    # --- a denied call is reported, and the run still finishes
    run_id = send(alice, conv["id"], "Use the calculate tool to compute 99 * 101.")

    def deny(pending):
        for a in pending:
            alice.post(f"/api/approvals/{a['id']}", json={"decision": "deny", "note": "not now"})

    events = follow_run(alice, run_id, on_approval=deny)
    assert events[-1]["run"]["status"] == "succeeded"
    assert any(a["status"] == "denied" for a in alice.get(f"/api/runs/{run_id}/approvals").json())

    # --- versions and rollback
    cfg2 = {
        **calc["config"],
        "approval_tools": [],
        "instructions": "Use calculate. Reply with the number only.",
    }
    r = alice.patch(f"/api/agents/{calc['id']}", json={"config": cfg2, "note": "no approvals"})
    assert r.json()["current_version"] == 2
    r = alice.post(f"/api/agents/{calc['id']}/rollback", json={"version": 1})
    assert r.json()["current_version"] == 3 and r.json()["config"]["approval_tools"] == ["calculate"]
    assert [v["version"] for v in alice.get(f"/api/agents/{calc['id']}/versions").json()] == [3, 2, 1]

    # --- the supervisor delegates to a custom agent and to a department
    writer = alice.post(
        f"/api/workspaces/{ws}/agents",
        json={
            "name": "Haiku writer",
            "slug": "haiku-writer",
            "config": {
                "description": "Writes one haiku on a given topic.",
                "instructions": "Write one haiku.",
            },
        },
    ).json()
    lead = alice.post(
        f"/api/workspaces/{ws}/agents",
        json={
            "name": "Poetry editor",
            "slug": "poetry-editor",
            "config": {
                "description": "Leads the poetry department.",
                "instructions": "Assign the writing to haiku-writer with the assign tool, then return its poem.",
            },
        },
    ).json()
    dept = alice.post(
        f"/api/workspaces/{ws}/departments",
        json={"name": "Poetry", "slug": "poetry", "lead_agent_id": lead["id"], "member_ids": [writer["id"]]},
    ).json()
    assert dept["key"] == "dept:poetry"

    sup = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    run_id = send(
        alice,
        sup["id"],
        'Call the delegate tool exactly once with specialist "dept:poetry" and task "a haiku about the sea". '
        "Then show me the poem.",
    )
    assert follow_run(alice, run_id)[-1]["run"]["status"] == "succeeded"
    parts = alice.get(f"/api/conversations/{sup['id']}").json()["messages"][-1]["parts"]
    calls = [p for p in parts if p["type"] == "tool_call" and p["name"] == "delegate"]
    assert calls and calls[0]["args"]["specialist"] == "dept:poetry", parts

    # --- workforce dashboard reflects all of it
    wf = alice.get(f"/api/workspaces/{ws}/workforce").json()
    by_key = {a["key"]: a for a in wf["agents"]}
    assert by_key["careful-calculator"]["chats"] >= 2 and by_key["careful-calculator"]["kind"] == "custom"
    assert by_key["supervisor"]["runs"] >= 1
    assert by_key["poetry-editor"]["delegations"] >= 1  # recorded under the lead's agent id
    assert by_key["haiku-writer"]["delegations"] >= 1  # assigned by the lead
    assert wf["totals"]["runs"] >= 5

    # --- agent builder: draft from a description (background job)
    r = alice.post(
        f"/api/workspaces/{ws}/agents/draft",
        json={"description": "An agent that searches the web for news about solar energy and summarises it."},
    )
    assert r.status_code == 202, r.text
    job = wait_job(alice, r.json()["id"], timeout=300)
    assert job["status"] == "succeeded", job
    draft = job["output"]["draft"]
    assert draft["name"] and set(draft["tools"]) <= set(tools)

    # --- isolation: bob sees none of it and cannot cross-link
    for path in (
        f"/api/workspaces/{ws}/agents",
        f"/api/agents/{calc['id']}",
        f"/api/agents/{calc['id']}/versions",
        f"/api/workspaces/{ws}/departments",
        f"/api/departments/{dept['id']}",
        f"/api/workspaces/{ws}/workforce",
        f"/api/workspaces/{ws}/approvals",
        f"/api/runs/{run_id}/approvals",
        f"/api/conversations/{conv['id']}/agent",
    ):
        assert bob.get(path).status_code == 404, path
    assert bob.patch(f"/api/agents/{calc['id']}", json={"name": "x"}).status_code == 404
    assert bob.delete(f"/api/agents/{calc['id']}").status_code == 404
    bob_conv = bob.post(f"/api/workspaces/{bob_ws}/conversations", json={}).json()
    assert (
        bob.put(f"/api/conversations/{bob_conv['id']}/agent", json={"agent_id": calc["id"]}).status_code
        == 404
    )
    r = bob.post(f"/api/workspaces/{bob_ws}/departments", json={"name": "x", "lead_agent_id": lead["id"]})
    assert r.status_code == 422
    # bob's supervisor cannot reach alice's agents: they are not in his roster
    bob_run = send(
        bob, bob_conv["id"], 'Call the delegate tool with specialist "haiku-writer" and task "a haiku".'
    )
    assert follow_run(bob, bob_run)[-1]["run"]["status"] == "succeeded"
    bob_wf = bob.get(f"/api/workspaces/{bob_ws}/workforce").json()
    assert "haiku-writer" not in {a["key"] for a in bob_wf["agents"]}

    # --- audit trail
    audit = admin.get("/api/admin/audit", params={"action": "agent.tool_approval"}).json()
    assert any(a["target_id"] == approved_run and a["details"]["decision"] == "approved" for a in audit)
