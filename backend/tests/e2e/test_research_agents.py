# SPDX-License-Identifier: AGPL-3.0-or-later
"""Web research tools and supervisor delegation, end to end against the live model and services."""

from __future__ import annotations

import json

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client


def ask(c, ws: str, text: str) -> dict:
    conv = c.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    r = c.post(f"/api/conversations/{conv['id']}/messages", json={"content": text})
    assert r.status_code == 201, r.text
    run_id = r.json()["run"]["id"]
    done = None
    with c.stream("GET", f"/api/runs/{run_id}/events", timeout=600) as s:
        for line in s.iter_lines():
            if line.startswith("data: "):
                ev = json.loads(line[6:])
                if ev["type"] == "done":
                    done = ev
                    break
    assert done and done["run"]["status"] == "succeeded", done
    full = c.get(f"/api/conversations/{conv['id']}").json()
    msg = next(m for m in full["messages"] if m["role"] == "assistant")
    return {"msg": msg, "run": done["run"]}


def test_web_search_and_delegation(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]

    out = ask(
        alice,
        ws,
        "Use web_search to find in which year the Eiffel Tower was completed. Answer with the year and the URL "
        "of a source you used.",
    )
    names = [p["name"] for p in out["msg"]["parts"] if p["type"] == "tool_call"]
    assert "web_search" in names, names
    assert "1889" in out["msg"]["content"] and "http" in out["msg"]["content"], out["msg"]["content"]

    out = ask(
        alice,
        ws,
        "Delegate this to the planner specialist with the delegate tool: a three-step plan for a small picnic. "
        "Then show me the plan.",
    )
    calls = [p for p in out["msg"]["parts"] if p["type"] == "tool_call" and p["name"] == "delegate"]
    assert calls and calls[0]["args"]["specialist"] == "planner", out["msg"]["parts"]
    results = [p for p in out["msg"]["parts"] if p["type"] == "tool_result" and p["name"] == "delegate"]
    assert results and results[0]["content"].lstrip("'\"").startswith("[Planner]"), results
    assert out["run"]["usage"]["delegations"] == 1, out["run"]["usage"]
