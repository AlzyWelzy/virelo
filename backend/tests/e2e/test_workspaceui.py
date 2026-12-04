# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the workspace experience against a running stack, through Traefik.

Home dashboard, usage and onboarding; workspace search; chat attachments read by the agent; regenerate and
edit-and-resend; invitations by email (existing account and new address); and cross-workspace isolation for
every new endpoint.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_workspaceui.py
"""

from __future__ import annotations

import json
import uuid

import pyotp

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    DOMAIN,
    PW,
    client,
    make_admin,
    outbox_token,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)

NOTES = b"# Launch notes\n\nThe Quillfeather launch is on Tuesday the 14th, at the harbour.\n"


def admin_client(db):
    email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def wait_done(c, run_id: str) -> dict:
    with c.stream("GET", f"/api/runs/{run_id}/events", timeout=600) as s:
        for line in s.iter_lines():
            if line.startswith("data: "):
                ev = json.loads(line[6:])
                if ev["type"] == "done":
                    return ev["run"]
    raise AssertionError("stream ended without a done event")


def signup_with_email(db, admin, email: str):
    c = client()
    assert (
        c.post("/api/auth/signup", json={"email": email, "password": PW, "name": "Invitee"}).status_code
        == 201
    )
    r = c.post("/api/auth/verify-email", json={"token": outbox_token(db, email, "/verify-email")})
    assert r.json()["status"] == "pending_approval", r.text
    users = admin.get("/api/admin/users", params={"status": "pending_approval", "q": email}).json()
    assert admin.post(f"/api/admin/users/{users[0]['id']}/approve").status_code == 200
    assert c.post("/api/auth/login", json={"email": email, "password": PW}).status_code == 200
    return c


def test_workspace_experience(owner_db):  # noqa: F811  (pytest fixture)
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    bob_email, bob = signup_and_activate(owner_db, admin, "bob")
    _, carol = signup_and_activate(owner_db, admin, "carol")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    # --- onboarding starts empty; home and usage load
    ob = alice.get("/api/me/onboarding").json()
    assert ob == {"workspace": True, "upload": False, "ask": False, "web_search": False}, ob
    home = alice.get(f"/api/workspaces/{ws}/home").json()
    assert home["workspace"]["id"] == ws and home["counts"]["conversations"] == 0
    assert set(home["knowledge"]) >= {"collections", "documents", "ready", "indexing", "failed", "chunks"}
    usage = {i["key"]: i for i in alice.get("/api/me/usage").json()["items"]}
    assert {"max_concurrent_runs", "daily_tokens", "max_storage_gb", "max_workspaces"} <= set(usage)
    assert usage["max_workspaces"]["used"] == 1

    # --- attach a file to a message; the agent reads it with read_attachment
    r = alice.post(
        f"/api/workspaces/{ws}/assets", files={"file": ("launch-notes.md", NOTES, "text/markdown")}
    )
    assert r.status_code == 201, r.text
    asset = r.json()
    assert alice.get("/api/me/onboarding").json()["upload"] is True
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    r = alice.post(
        f"/api/conversations/{conv['id']}/messages",
        json={"content": "On which day is the launch? Read the attached file.", "attachments": [asset["id"]]},
    )
    assert r.status_code == 201, r.text
    msg = r.json()["message"]
    assert msg["parts"] == [
        {
            "type": "attachment",
            "id": asset["id"],
            "name": "launch-notes.md",
            "mime": asset["mime"],
            "kind": asset["kind"],
            "size_bytes": len(NOTES),
        }
    ]
    run = wait_done(alice, r.json()["run"]["id"])
    assert run["status"] == "succeeded", run
    full = alice.get(f"/api/conversations/{conv['id']}").json()
    answer = full["messages"][-1]
    assert answer["role"] == "assistant"
    assert any(p["type"] == "tool_call" and p["name"] == "read_attachment" for p in answer["parts"]), answer[
        "parts"
    ]
    assert "tuesday" in answer["content"].lower(), answer["content"]
    # The title comes from the user's own words, never from the note that lists the attached files for the agent.
    assert "user attached these files" not in full["title"].lower() and "[" not in full["title"], full[
        "title"
    ]

    # --- regenerate: the old answer is replaced, history stays two messages
    r = alice.post(f"/api/conversations/{conv['id']}/retry", json={})
    assert r.status_code == 201, r.text
    assert alice.post(f"/api/conversations/{conv['id']}/retry", json={}).status_code == 409  # one at a time
    assert wait_done(alice, r.json()["run"]["id"])["status"] == "succeeded"
    msgs = alice.get(f"/api/conversations/{conv['id']}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[1]["id"] != answer["id"]
    assert msgs[0]["run_id"] == r.json()["run"]["id"]

    # --- edit and resend: new text, attachments removed
    r = alice.post(
        f"/api/conversations/{conv['id']}/retry",
        json={
            "content": "Use the calculate tool: what is 12 * 12? Reply with just the number.",
            "attachments": [],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["message"]["parts"] == [] and r.json()["message"]["content"].startswith(
        "Use the calculate"
    )
    assert wait_done(alice, r.json()["run"]["id"])["status"] == "succeeded"
    msgs = alice.get(f"/api/conversations/{conv['id']}").json()["messages"]
    assert len(msgs) == 2 and "144" in msgs[1]["content"], msgs

    # --- search: conversation title and message text, file names; wildcards are literal
    found = alice.get(f"/api/workspaces/{ws}/search", params={"q": "launch-notes"}).json()["results"]
    assert [f["id"] for f in found["files"]] == [asset["id"]]
    found = alice.get(
        f"/api/workspaces/{ws}/search", params={"q": "12 * 12", "types": "conversations"}
    ).json()
    assert [c["id"] for c in found["results"]["conversations"]] == [conv["id"]]
    assert set(found["results"]) == {"conversations"}
    assert alice.get(f"/api/workspaces/{ws}/search", params={"q": "%"}).json()["results"]["files"] == []
    assert alice.get(f"/api/workspaces/{ws}/search", params={"q": "x", "types": "users"}).status_code == 422

    # --- isolation: bob (another workspace) sees none of it
    assert bob.get(f"/api/workspaces/{ws}/home").status_code == 404
    assert bob.get(f"/api/workspaces/{ws}/search", params={"q": "launch"}).status_code == 404
    assert (
        bob.get(f"/api/workspaces/{bob_ws}/search", params={"q": "launch"}).json()["results"]["files"] == []
    )
    assert bob.post(f"/api/conversations/{conv['id']}/retry", json={}).status_code == 404
    assert bob.get(f"/api/workspaces/{ws}/invitations").status_code == 404
    bob_conv = bob.post(f"/api/workspaces/{bob_ws}/conversations", json={}).json()
    r = bob.post(
        f"/api/conversations/{bob_conv['id']}/messages", json={"content": "x", "attachments": [asset["id"]]}
    )
    assert r.status_code == 422, r.text  # another workspace's file cannot be attached
    assert alice.get(f"/api/workspaces/{bob_ws}/invitations").status_code == 404

    # --- invitations: an existing account (bob) as viewer
    assert bob.post(f"/api/workspaces/{ws}/invitations", json={"email": bob_email}).status_code == 404
    r = alice.post(f"/api/workspaces/{ws}/invitations", json={"email": bob_email.upper(), "role": "viewer"})
    assert r.status_code == 201, r.text
    inv = r.json()
    assert inv["status"] == "pending" and inv["role"] == "viewer"
    assert alice.post(f"/api/workspaces/{ws}/invitations", json={"email": bob_email}).status_code == 409
    mine = bob.get("/api/me/invitations").json()
    assert [i["id"] for i in mine] == [inv["id"]] and mine[0]["workspace_name"]
    # carol cannot see, accept or decline an invitation addressed to bob
    assert carol.get("/api/me/invitations").json() == []
    assert carol.post(f"/api/invitations/{inv['id']}/accept").status_code == 404
    assert carol.post(f"/api/invitations/{inv['id']}/decline").status_code == 404
    assert carol.delete(f"/api/invitations/{inv['id']}").status_code == 404
    r = bob.post(f"/api/invitations/{inv['id']}/accept")
    assert r.status_code == 200 and r.json()["role"] == "viewer", r.text
    assert bob.post(f"/api/invitations/{inv['id']}/accept").status_code == 409  # no longer open
    assert bob.get(f"/api/workspaces/{ws}/home").status_code == 200
    # a viewer reads but cannot regenerate, edit or manage invitations
    assert bob.post(f"/api/conversations/{conv['id']}/retry", json={}).status_code == 403
    assert bob.get(f"/api/workspaces/{ws}/invitations").status_code == 403
    assert bob.post(f"/api/workspaces/{ws}/invitations", json={"email": "x@example.com"}).status_code == 403
    assert (
        alice.post(f"/api/workspaces/{ws}/invitations", json={"email": bob_email}).status_code == 409
    )  # member

    # --- a new address: invited before the account exists, accepted after approval; revoke works
    new_email = f"e2e-invitee-{uuid.uuid4().hex[:8]}@{DOMAIN}"
    inv2 = alice.post(f"/api/workspaces/{ws}/invitations", json={"email": new_email, "role": "member"}).json()
    gone = alice.post(
        f"/api/workspaces/{ws}/invitations", json={"email": f"e2e-x-{uuid.uuid4().hex[:6]}@{DOMAIN}"}
    ).json()
    assert alice.delete(f"/api/invitations/{gone['id']}").status_code == 204
    listed = {i["id"]: i["status"] for i in alice.get(f"/api/workspaces/{ws}/invitations").json()}
    assert (
        listed[inv2["id"]] == "pending"
        and listed[gone["id"]] == "revoked"
        and listed[inv["id"]] == "accepted"
    )
    newbie = signup_with_email(owner_db, admin, new_email)
    assert [i["id"] for i in newbie.get("/api/me/invitations").json()] == [inv2["id"]]
    r = newbie.post(f"/api/invitations/{inv2['id']}/decline")
    assert r.status_code == 204
    assert newbie.post(f"/api/invitations/{inv2['id']}/accept").status_code == 409
    assert newbie.get(f"/api/workspaces/{ws}/home").status_code == 404
