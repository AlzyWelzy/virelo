# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the developer platform against a running stack, through Traefik.

Covers webhooks (CRUD, URL refusals, roles, secrets shown once, test event, delivery log, redelivery,
rotation, disable), the workspace event log fed by a real upload, and the MCP endpoint with API keys,
plus cross-workspace isolation for all of it.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_devplatform.py

Deliveries go to https://example.com/ (a reserved, public test domain). Whether it answers 2xx is not
asserted, only that each delivery was attempted and recorded. The worker needs outbound internet for the
delivery itself; without it the deliveries are recorded as failed with a connection error.
"""

from __future__ import annotations

import json
import time

import httpx
from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    BASE,
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client

RECEIVER = "https://example.com/virelo-e2e-webhook"
TERMINAL = ("succeeded", "failed", "cancelled")


def wait_for(fn, timeout: float = 90, every: float = 1.5):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise AssertionError(f"condition not met in {timeout}s (last: {last!r})")


def mcp(key: str | None, method: str, params: dict | None = None, cookies: httpx.Cookies | None = None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    with httpx.Client(base_url=BASE, timeout=120, cookies=cookies) as c:
        r = c.post(
            "/api/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        )
    if r.status_code != 200:
        return r.status_code, r.text
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        data = [line[6:] for line in r.text.splitlines() if line.startswith("data: ")]
        return 200, json.loads(data[-1])
    return 200, r.json()


def call_tool(key: str, name: str, arguments: dict) -> dict:
    status, res = mcp(key, "tools/call", {"name": name, "arguments": arguments})
    assert status == 200, res
    return res["result"]


def tool_text(result: dict) -> str:
    return "\n".join(c.get("text", "") for c in result.get("content", []))


def test_devplatform(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    carol_email, carol = signup_and_activate(owner_db, admin, "carol")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = alice.post(f"/api/workspaces/{ws}/members", json={"email": carol_email, "role": "member"})
    assert r.status_code == 201, r.text

    # --- catalogue
    types = {t["type"] for t in alice.get("/api/webhooks/event-types").json()}
    assert {
        "run.succeeded",
        "job.failed",
        "asset.created",
        "knowledge.document.ready",
        "webhook.ping",
    } <= types

    # --- URL and filter validation: private, internal and malformed targets are refused
    for url in (
        "http://127.0.0.1/hook",
        "http://localhost/hook",
        "http://api:8000/api/health",
        "http://postgres:5432/",
        "http://10.0.0.1/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/hook",
        "http://[::ffff:127.0.0.1]/hook",
        "https://user:secret@example.com/hook",
        "ftp://example.com/hook",
        "not a url",
    ):
        r = alice.post(f"/api/workspaces/{ws}/webhooks", json={"url": url, "events": ["*"]})
        assert r.status_code == 422, (url, r.status_code, r.text)
    r = alice.post(f"/api/workspaces/{ws}/webhooks", json={"url": RECEIVER, "events": ["nope.event"]})
    assert r.status_code == 422

    # --- create: the secret is returned exactly once and stored only encrypted
    r = alice.post(
        f"/api/workspaces/{ws}/webhooks", json={"url": RECEIVER, "events": ["asset.*"], "name": "e2e hook"}
    )
    assert r.status_code == 201, r.text
    hook = r.json()
    secret = hook["secret"]
    assert secret.startswith("whsec_") and hook["secret_hint"].startswith("whsec_") and hook["active"]
    listed = alice.get(f"/api/workspaces/{ws}/webhooks").json()
    assert [h["id"] for h in listed] == [hook["id"]]
    assert "secret" not in listed[0] and secret not in json.dumps(listed)
    got = alice.get(f"/api/webhooks/{hook['id']}").json()
    assert "secret" not in got and secret not in json.dumps(got)
    with owner_db.begin() as c:
        enc = c.execute(text("select secret_enc from webhooks where id = :i"), {"i": hook["id"]}).scalar_one()
    assert secret.encode() not in bytes(enc)

    # --- roles: a member gets 403 on the list and cannot even see the webhook (RLS: 404)
    assert carol.get(f"/api/workspaces/{ws}/webhooks").status_code == 403
    assert carol.post(f"/api/workspaces/{ws}/webhooks", json={"url": RECEIVER}).status_code == 403
    assert carol.get(f"/api/webhooks/{hook['id']}").status_code == 404
    assert carol.patch(f"/api/webhooks/{hook['id']}", json={"active": False}).status_code == 404
    assert carol.post(f"/api/webhooks/{hook['id']}/ping").status_code == 404

    # --- isolation: another workspace's user sees nothing and changes nothing
    assert bob.get(f"/api/workspaces/{ws}/webhooks").status_code == 404
    assert bob.post(f"/api/workspaces/{ws}/webhooks", json={"url": RECEIVER}).status_code == 404
    assert bob.get(f"/api/webhooks/{hook['id']}").status_code == 404
    assert bob.patch(f"/api/webhooks/{hook['id']}", json={"url": "http://127.0.0.1/"}).status_code == 404
    assert bob.post(f"/api/webhooks/{hook['id']}/rotate-secret").status_code == 404
    assert bob.post(f"/api/webhooks/{hook['id']}/ping").status_code == 404
    assert bob.get(f"/api/webhooks/{hook['id']}/deliveries").status_code == 404
    assert bob.delete(f"/api/webhooks/{hook['id']}").status_code == 404
    assert bob.get(f"/api/workspaces/{ws}/events").status_code == 404

    # --- a real upload emits asset.created; every member can read the event log
    r = alice.post(
        f"/api/workspaces/{ws}/assets",
        files={"file": ("e2e-notes.md", b"# Notes\n\nThe heron code is 4417.\n")},
    )
    assert r.status_code == 201, r.text
    asset = r.json()

    def asset_event():
        evs = carol.get(f"/api/workspaces/{ws}/events", params={"type": "asset.*"}).json()
        return next((e for e in evs if e["data"].get("asset_id") == asset["id"]), None)

    ev = wait_for(asset_event)
    assert ev["type"] == "asset.created" and ev["workspace_id"] == ws and ev["data"]["name"] == "e2e-notes.md"
    assert set(ev) == {"id", "type", "created_at", "workspace_id", "data"}
    # Events of one workspace never show up in another one's log.
    bob_events = bob.get(f"/api/workspaces/{bob_ws}/events").json()
    assert not any(e["data"].get("asset_id") == asset["id"] for e in bob_events)

    # --- ...and is delivered to the subscribed webhook (attempted and logged)
    def asset_delivery():
        ds = alice.get(
            f"/api/webhooks/{hook['id']}/deliveries", params={"event_type": "asset.created"}
        ).json()
        return next((d for d in ds if d["event_id"] == ev["id"] and d["attempts"] >= 1), None)

    d = wait_for(asset_delivery, timeout=120)
    assert d["max_attempts"] > 1 and d["status"] in ("succeeded", "retrying", "failed"), d
    assert d["response_status"] is not None or d["error"], d
    full = alice.get(f"/api/webhook-deliveries/{d['id']}").json()
    assert full["payload"]["id"] == ev["id"] and full["payload"]["type"] == "asset.created"
    assert secret not in json.dumps(full)
    assert carol.get(f"/api/webhook-deliveries/{d['id']}").status_code == 404
    assert bob.get(f"/api/webhook-deliveries/{d['id']}").status_code == 404
    assert bob.post(f"/api/webhook-deliveries/{d['id']}/redeliver").status_code == 404

    # --- test event: one attempt, recorded with its outcome
    r = alice.post(f"/api/webhooks/{hook['id']}/ping")
    assert r.status_code == 202, r.text
    ping = r.json()
    assert ping["event_type"] == "webhook.ping" and ping["max_attempts"] == 1

    def ping_done():
        x = alice.get(f"/api/webhook-deliveries/{ping['id']}").json()
        return x if x["status"] in TERMINAL else None

    ping = wait_for(ping_done)
    assert ping["attempts"] == 1 and ping["status"] in ("succeeded", "failed")
    assert ping["payload"]["data"]["webhook_id"] == hook["id"]

    # --- manual redelivery: same event id, new single-attempt delivery
    r = alice.post(f"/api/webhook-deliveries/{d['id']}/redeliver")
    assert r.status_code == 202, r.text
    again = r.json()
    assert again["redelivery_of"] == d["id"] and again["event_id"] == ev["id"] and again["max_attempts"] == 1

    # --- rotation returns a new secret once
    r = alice.post(f"/api/webhooks/{hook['id']}/rotate-secret")
    assert r.status_code == 200 and r.json()["secret"] != secret and r.json()["secret"].startswith("whsec_")
    assert "secret" not in alice.get(f"/api/webhooks/{hook['id']}").json()

    # --- updates are validated (no switching to an internal URL later); disabling blocks sends
    r = alice.patch(f"/api/webhooks/{hook['id']}", json={"url": "http://127.0.0.1:8000/"})
    assert r.status_code == 422
    r = alice.patch(f"/api/webhooks/{hook['id']}", json={"active": False})
    assert r.status_code == 200 and r.json()["active"] is False and r.json()["disabled_reason"]
    assert alice.post(f"/api/webhooks/{hook['id']}/ping").status_code == 409
    r = alice.patch(f"/api/webhooks/{hook['id']}", json={"active": True})
    assert r.json()["active"] is True and r.json()["failure_count"] == 0

    # --- audit trail
    with owner_db.begin() as c:
        actions = {
            row[0]
            for row in c.execute(text("select action from audit_log where target_id = :t"), {"t": hook["id"]})
        }
    assert {"webhook.create", "webhook.rotate_secret", "webhook.update"} <= actions, actions

    # --- MCP: API keys only, tools act as the key's user
    alice_key = alice.post("/api/auth/api-keys", json={"name": "e2e-mcp"}).json()["key"]
    bob_key = bob.post("/api/auth/api-keys", json={"name": "e2e-mcp"}).json()["key"]
    assert mcp(None, "tools/list")[0] == 401
    assert mcp("vk_not_a_real_key", "tools/list")[0] == 401
    # A signed-in browser session is not enough.
    assert mcp(None, "tools/list", cookies=alice.cookies)[0] == 401

    status, init = mcp(
        alice_key,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1"}},
    )
    assert status == 200 and init["result"]["serverInfo"]["name"] == "Virelo", init
    status, tools = mcp(alice_key, "tools/list")
    names = {t["name"] for t in tools["result"]["tools"]}
    assert {"search_knowledge", "list_assets", "get_asset_text", "chat", "submit_job", "job_status"} <= names

    res = call_tool(alice_key, "list_workspaces", {})
    assert not res.get("isError") and ws in tool_text(res) and bob_ws not in tool_text(res)
    res = call_tool(alice_key, "list_assets", {"workspace_id": ws})
    assert not res.get("isError") and asset["id"] in tool_text(res)
    res = call_tool(alice_key, "get_asset_text", {"asset_id": asset["id"]})
    assert not res.get("isError") and "heron code is 4417" in tool_text(res)

    # Isolation through MCP: bob's key cannot reach alice's workspace or files, and vice versa.
    res = call_tool(bob_key, "get_asset_text", {"asset_id": asset["id"]})
    assert res.get("isError") and "4417" not in tool_text(res)
    res = call_tool(bob_key, "list_assets", {"workspace_id": ws})
    assert res.get("isError") and asset["id"] not in tool_text(res)
    res = call_tool(bob_key, "search_knowledge", {"query": "heron code", "workspace_id": ws})
    assert res.get("isError")
    res = call_tool(
        alice_key, "submit_job", {"kind": "knowledge.ingest", "input": {}, "workspace_id": bob_ws}
    )
    assert res.get("isError")
    res = call_tool(bob_key, "job_status", {"job_id": "00000000-0000-0000-0000-000000000000"})
    assert res.get("isError")

    # --- delete: the webhook and its delivery log are gone
    assert alice.delete(f"/api/webhooks/{hook['id']}").status_code == 204
    assert alice.get(f"/api/webhooks/{hook['id']}").status_code == 404
    with owner_db.begin() as c:
        left = c.execute(
            text("select count(*) from webhook_deliveries where webhook_id = :i"), {"i": hook["id"]}
        ).scalar_one()
    assert left == 0
