# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the Community Hub against a running stack, through Traefik.

Exports an agent, an automation and a prompt library from one workspace as a signed package, imports it into
another workspace with a preview, checks the signature against the installation's publisher key, the security
review (high-risk tools withheld, automation disabled, secrets not carried) and conflict handling on a second
import, refuses a tampered package, and checks that other users and viewers cannot reach any of it.

Installing from a Hub index is covered by unit tests with httpx.MockTransport (tests/unit/test_hub_index.py):
the SSRF guard refuses private addresses by design, so a throwaway index server inside the stack cannot be used.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_hub.py
"""

from __future__ import annotations

import io
import json
import time
import uuid
import zipfile

import pyotp

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)


def wait_job(c, job_id: str, timeout: float = 300) -> dict:
    deadline = time.time() + timeout
    j: dict = {}
    while time.time() < deadline:
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(1.5)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def wait_import(c, import_id: str, statuses: tuple[str, ...], timeout: float = 300) -> dict:
    deadline = time.time() + timeout
    imp: dict = {}
    while time.time() < deadline:
        imp = c.get(f"/api/hub/imports/{import_id}").json()
        if imp["status"] in statuses:
            return imp
        time.sleep(1.5)
    raise AssertionError(f"import {import_id} stayed {imp.get('status')}: {imp.get('error')}")


def upload(c, ws: str, data: bytes, name: str = "pack.vpkg"):
    return c.post(
        f"/api/workspaces/{ws}/hub/imports", files={"file": (name, data, "application/octet-stream")}
    )


def test_hub_export_import_signature(owner_db):  # noqa: F811  (pytest fixture)
    a_email, a_secret = make_admin(owner_db)
    admin = client()
    admin.post("/api/auth/login", json={"email": a_email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(a_secret).now()}).status_code == 200
    _, alice = signup_and_activate(owner_db, admin, "hubalice")
    bob_email, bob = signup_and_activate(owner_db, admin, "hubbob")

    ws_a = alice.post("/api/workspaces", json={"name": "Hub source"}).json()["id"]
    ws_b = alice.post("/api/workspaces", json={"name": "Hub target"}).json()["id"]

    # --- things to share
    r = alice.post(
        f"/api/workspaces/{ws_a}/agents",
        json={
            "name": "Release notes writer",
            "slug": "release-notes",
            "config": {
                "description": "Writes release notes from a change list",
                "instructions": "Write clear, short release notes.",
                "tools": ["calculate", "http_request"],
                "approval_tools": ["http_request"],
            },
        },
    )
    assert r.status_code == 201, r.text
    agent_a = r.json()["id"]
    assert (
        alice.put(
            f"/api/workspaces/{ws_a}/automation-secrets/E2E_HUB_TOKEN",
            json={"value": "hub-secret-value-77", "allowed_hosts": ["api.example.com"]},
        ).status_code
        == 200
    )
    nodes = [
        {"id": "start", "type": "trigger.manual", "config": {}},
        {
            "id": "call",
            "type": "http.request",
            "config": {
                "method": "GET",
                "url": "https://api.example.com/status",
                "headers": {
                    "Authorization": "{{ secrets.E2E_HUB_TOKEN }}",
                    "X-Literal-Token": "abc-literal-999",
                },
            },
        },
    ]
    edges = [{"id": "e1", "source": "start", "target": "call"}]
    r = alice.post(
        f"/api/workspaces/{ws_a}/automations",
        json={"name": "Status check", "graph": {"nodes": nodes, "edges": edges}},
    )
    assert r.status_code == 201, r.text
    auto_a = r.json()["id"]
    r = alice.post(
        f"/api/workspaces/{ws_a}/hub/library",
        json={
            "kind": "prompt_library",
            "name": "Support replies",
            "data": {"prompts": [{"title": "Apology", "text": "Write a short apology for {{issue}}."}]},
        },
    )
    assert r.status_code == 201, r.text
    lib_a = r.json()["id"]

    # --- export (signed with the installation key)
    r = alice.post(
        f"/api/workspaces/{ws_a}/hub/exports",
        json={
            "name": "e2e-release-kit",
            "version": "1.0.0",
            "licence": "Apache-2.0",
            "author": "E2E",
            "description": "End-to-end test package",
            "items": {"agents": [agent_a], "automations": [auto_a], "library_items": [lib_a]},
        },
    )
    assert r.status_code == 202, r.text
    job = wait_job(alice, r.json()["job_id"])
    assert job["status"] == "succeeded", job
    out = job["output"]
    assert out["signed"] and len(out["fingerprint"]) == 64
    assert "http_request" in out["permissions"]["sensitive_tools"]
    data = alice.get(f"/api/assets/{out['asset_id']}/content", params={"download": "true"}).content
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = set(zf.namelist())
    assert {"manifest.json", "signature.json"} <= names
    blob = b"".join(zf.read(n) for n in names)
    assert b"hub-secret-value-77" not in blob and b"abc-literal-999" not in blob  # no secrets travel
    assert json.loads(zf.read("manifest.json"))["permissions"]["secrets"]

    key = admin.get("/api/admin/hub").json()["publisher_key"]
    assert key["fingerprint"] == out["fingerprint"]

    # --- import preview in the other workspace
    r = upload(alice, ws_b, data)
    assert r.status_code == 201, r.text
    imp = r.json()
    an = imp["analysis"]
    assert an["signature"]["status"] == "valid"
    assert an["signature"]["fingerprint"] == key["fingerprint"]
    assert an["signature"]["trust"] == "own" and an["signature"]["verified"]
    assert an["policy"]["allowed"]
    by_ref = {i["ref"]: i for i in an["items"]}
    agent_item = next(i for i in an["items"] if i["kind"] == "agent")
    assert agent_item["status"] == "new" and agent_item["review"]["sensitive_tools"] == ["http_request"]
    auto_item = next(i for i in an["items"] if i["kind"] == "automation")
    assert auto_item["review"]["secrets_missing"]  # the target workspace has no such secrets
    assert len(by_ref) == 3

    # --- cross-workspace isolation: bob is not a member of either workspace
    assert bob.get(f"/api/hub/imports/{imp['id']}").status_code == 404
    assert bob.post(f"/api/hub/imports/{imp['id']}/apply", json={}).status_code == 404
    assert bob.get(f"/api/workspaces/{ws_b}/hub/installed").status_code == 404
    assert bob.get(f"/api/workspaces/{ws_a}/hub/library").status_code == 404
    assert bob.get(f"/api/workspaces/{ws_a}/hub/exportable").status_code == 404
    assert upload(bob, ws_b, data).status_code == 404
    assert (
        bob.post(
            f"/api/workspaces/{ws_a}/hub/exports",
            json={"name": "x", "licence": "MIT", "author": "b", "items": {"agents": [agent_a]}},
        ).status_code
        == 404
    )
    # bob's own workspace can't export alice's agent either: the job fails, it does not leak
    ws_bob = bob.post("/api/workspaces", json={"name": "Bob's"}).json()["id"]
    r = bob.post(
        f"/api/workspaces/{ws_bob}/hub/exports",
        json={"name": "steal", "licence": "MIT", "author": "b", "items": {"agents": [agent_a]}},
    )
    assert r.status_code == 202
    assert wait_job(bob, r.json()["job_id"])["status"] == "failed"

    # --- apply: high-risk tools are withheld unless confirmed; automation arrives disabled
    r = alice.post(f"/api/hub/imports/{imp['id']}/apply", json={})
    assert r.status_code == 202, r.text
    done = wait_import(alice, imp["id"], ("applied", "ready", "failed"))
    assert done["status"] == "applied", done
    res = done["result"]
    assert any(s["name"] == "E2E_HUB_TOKEN" for s in res["secrets_to_fill"])
    agents_b = alice.get(f"/api/workspaces/{ws_b}/agents").json()
    assert len(agents_b) == 1
    ag = agents_b[0]
    assert ag["config"]["tools"] == ["calculate"] and ag["delegable"] is False
    autos_b = alice.get(f"/api/workspaces/{ws_b}/automations").json()
    assert len(autos_b) == 1 and autos_b[0]["enabled"] is False
    graph_b = alice.get(f"/api/automations/{autos_b[0]['id']}").json()["graph"]
    assert "abc-literal-999" not in json.dumps(graph_b)
    lib_b = alice.get(f"/api/workspaces/{ws_b}/hub/library").json()
    assert [x["name"] for x in lib_b] == ["Support replies"]
    installed = alice.get(f"/api/workspaces/{ws_b}/hub/installed").json()
    assert len(installed) == 1
    assert installed[0]["signer_fingerprint"] == key["fingerprint"] and installed[0]["version"] == "1.0.0"

    # --- importing again: everything is unchanged and skipped by default; a confirmed tool can be granted
    r = upload(alice, ws_b, data)
    assert r.status_code == 201, r.text
    again = r.json()
    statuses = {i["kind"]: (i["status"], i["default_action"]) for i in again["analysis"]["items"]}
    assert statuses["agent"][0] in ("unchanged", "conflict")
    assert again["analysis"]["is_update"]
    agent_ref = next(i["ref"] for i in again["analysis"]["items"] if i["kind"] == "agent")
    r = alice.post(
        f"/api/hub/imports/{again['id']}/apply",
        json={"items": {agent_ref: {"action": "rename", "confirm_tools": ["http_request"]}}},
    )
    assert r.status_code == 202, r.text
    assert wait_import(alice, again["id"], ("applied", "ready", "failed"))["status"] == "applied"
    agents_b = {a["slug"]: a for a in alice.get(f"/api/workspaces/{ws_b}/agents").json()}
    assert len(agents_b) == 2
    renamed = next(a for s, a in agents_b.items() if s != ag["slug"])
    assert renamed["config"]["tools"] == ["calculate", "http_request"]
    assert renamed["config"]["approval_tools"] == ["http_request"]  # confirmed, but still needs approval

    # --- a tampered package is refused before anything is stored
    evil = io.BytesIO()
    with zipfile.ZipFile(evil, "w") as z:
        for n in zf.namelist():
            body = zf.read(n)
            if n.startswith("items/agents/"):
                body = body.replace(b"calculate", b"run_command")
            z.writestr(n, body)
    r = upload(alice, ws_b, evil.getvalue())
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_package", r.text
    slip = io.BytesIO()
    with zipfile.ZipFile(slip, "w") as z:
        z.writestr("../../etc/evil", b"x")
    assert upload(alice, ws_b, slip.getvalue()).status_code == 422

    # --- viewers can read but not import
    assert (
        alice.post(f"/api/workspaces/{ws_b}/members", json={"email": bob_email, "role": "viewer"}).status_code
        == 201
    )
    assert bob.get(f"/api/workspaces/{ws_b}/hub/installed").status_code == 200
    assert upload(bob, ws_b, data).status_code == 403
    assert bob.post(f"/api/hub/imports/{again['id']}/apply", json={}).status_code == 403

    # --- uninstall removes what the package created (not what it replaced)
    r = alice.delete(f"/api/hub/installed/{installed[0]['id']}", params={"remove_items": "true"})
    assert r.status_code == 200, r.text
    assert alice.get(f"/api/workspaces/{ws_b}/hub/installed").json() == []
    assert alice.get(f"/api/workspaces/{ws_b}/automations").json() == []

    # --- the admin API is superadmin-only
    assert alice.get("/api/admin/hub").status_code == 403
    assert (
        alice.post("/api/admin/hub/sources", json={"url": "https://example.org/index.json"}).status_code
        == 403
    )
    r = admin.post("/api/admin/hub/sources", json={"url": "http://example.org/index.json"})
    assert r.status_code == 422  # https only
    unique = f"https://hub-e2e-{uuid.uuid4().hex[:8]}.invalid/index.json"
    r = admin.post("/api/admin/hub/sources", json={"url": unique, "enabled": False})
    assert r.status_code == 201, r.text
    assert any(s["url"] == unique for s in admin.get("/api/admin/hub/sources").json())
    assert admin.delete(f"/api/admin/hub/sources/{r.json()['id']}").status_code == 204
