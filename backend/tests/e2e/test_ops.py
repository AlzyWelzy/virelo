# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of self-healing operations against a running stack, through Traefik.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_ops.py

Covers: the ops monitor (schedule triggered on demand, component status and history), access control
(superadmin with MFA only; ordinary users see nothing, also at the database layer), incident workflow
(acknowledge, notes, analysis request, resolve), job admission pause (D-11) for every workspace, maintenance
windows, the optional alert webhook (SSRF refusal, secret never returned, stored encrypted) and, unless
VIRELO_E2E_OPS_RESTART_SERVICE is set to an empty string, one real restart of a harmless service through
worker -> recovery service -> restart-only socket proxy (default: node-exporter).
"""

from __future__ import annotations

import os
import time
import uuid

from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)

RESTART_SERVICE = os.environ.get("VIRELO_E2E_OPS_RESTART_SERVICE", "node-exporter")


def admin_client(db):
    import pyotp

    email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def wait_for(fn, timeout: float = 180, every: float = 3):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise AssertionError(f"condition not met within {timeout}s (last: {last!r})")


def test_ops_flow(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]
    assert ws != bob_ws

    # --- access: superadmin only; ordinary users and anonymous callers are refused
    for path in ("/api/admin/ops/summary", "/api/admin/ops/incidents", "/api/admin/ops/status"):
        assert alice.get(path).status_code == 403
        assert client().get(path).status_code == 401
    assert alice.post("/api/admin/ops/restart", json={"service": "api"}).status_code == 403
    assert alice.put("/api/admin/ops/admission", json={"paused": True}).status_code == 403

    # --- the monitor: trigger the schedule, wait for a full cycle
    before = admin.get("/api/admin/ops/summary").json().get("last_check_at")
    r = admin.post("/api/admin/ops/check-now")
    assert r.status_code == 202, r.text

    def cycle_done():
        s = admin.get("/api/admin/ops/summary").json()
        return s if s["last_check_at"] and s["last_check_at"] != before else None

    summary = wait_for(cycle_done)
    assert summary["monitor_stale"] is False
    status = {c["component"]: c for c in admin.get("/api/admin/ops/status").json()}
    assert status["service:api"]["status"] == "ok", status.get("service:api")
    assert status["service:postgres"]["status"] == "ok"
    assert status["endpoint:api"]["status"] == "ok"
    assert status["recovery"]["status"] == "ok", status["recovery"]
    assert status["disk:data"]["status"] in ("ok", "warning", "critical")
    assert "queue:virelo-main" in status and "backup" in status and "email" in status
    history = admin.get("/api/admin/ops/status/history", params={"days": 1}).json()
    assert isinstance(history, list)

    # --- cross-workspace and role isolation at the database layer: ops rows are invisible to users
    alice_id = alice.get("/api/auth/me").json()["user"]["id"]
    with owner_db.begin() as c:
        c.execute(text("SET LOCAL ROLE virelo_app"))
        c.execute(
            text("select set_config('virelo.user_id', :u, true), set_config('virelo.is_admin', 'off', true)"),
            {"u": alice_id},
        )
        for t in ("ops_components", "ops_incidents", "ops_actions", "ops_status_changes"):
            assert c.execute(text(f"select count(*) from {t}")).scalar_one() == 0, t
        assert c.execute(text("update ops_components set status = 'ok'")).rowcount == 0
    with owner_db.begin() as c:
        c.execute(text("SET LOCAL ROLE virelo_app"))
        c.execute(text("select set_config('virelo.is_admin', 'on', true)"))
        assert c.execute(text("select count(*) from ops_components")).scalar_one() > 0

    # --- incident workflow on a synthetic incident (no real outage needed; a warning, so no email goes out)
    inc_id = uuid.uuid4()
    with owner_db.begin() as c:
        c.execute(
            text("""insert into ops_incidents (id, key, component, category, title, severity, summary)
                    values (:id, :k, :k, 'endpoint', 'E2E synthetic incident', 'warning', 'synthetic')"""),
            {"id": inc_id, "k": f"e2e:{inc_id.hex[:8]}"},
        )
    try:
        assert alice.get(f"/api/admin/ops/incidents/{inc_id}").status_code == 403
        assert admin.get(f"/api/admin/ops/incidents/{uuid.uuid4()}").status_code == 404
        listed = admin.get("/api/admin/ops/incidents", params={"status": "open"}).json()
        assert any(i["id"] == str(inc_id) for i in listed)
        r = admin.post(f"/api/admin/ops/incidents/{inc_id}/acknowledge")
        assert r.status_code == 200 and r.json()["acknowledged_at"]
        r = admin.post(f"/api/admin/ops/incidents/{inc_id}/notes", json={"message": "looking at it"})
        assert r.status_code == 201
        r = admin.post(f"/api/admin/ops/incidents/{inc_id}/analyze")
        assert r.status_code in (202, 409), r.text  # 409 when the ops agent is switched off
        r = admin.post(f"/api/admin/ops/incidents/{inc_id}/resolve", json={"note": "e2e"})
        assert r.status_code == 200 and r.json()["status"] == "resolved"
        assert admin.post(f"/api/admin/ops/incidents/{inc_id}/resolve", json={}).status_code == 409
        detail = admin.get(f"/api/admin/ops/incidents/{inc_id}").json()
        kinds = [e["kind"] for e in detail["events"]]
        assert "resolved" in kinds and kinds.count("note") >= 2
        with owner_db.begin() as c:
            n = c.execute(
                text("select count(*) from audit_log where target_id = :i and action like 'ops.%'"),
                {"i": str(inc_id)},
            ).scalar_one()
        assert n >= 3  # acknowledged, note, resolved (+ analysis requested)
    finally:
        with owner_db.begin() as c:
            c.execute(text("delete from ops_incidents where id = :i"), {"i": inc_id})

    # --- D-11: paused admission refuses new jobs in every workspace with a clear message
    # A directly submittable kind (knowledge.ingest and agents.draft are not); it fails on its own later
    # (no such image), so it needs no model work.
    job = {
        "kind": "image.brand",
        "input": {"image_asset_id": str(uuid.uuid4()), "brand_kit_id": str(uuid.uuid4())},
    }
    r = admin.put("/api/admin/ops/admission", json={"paused": True, "reason": "e2e maintenance"})
    assert r.status_code == 200 and r.json()["paused"] is True
    try:
        for c_, w in ((alice, ws), (bob, bob_ws)):
            r = c_.post(f"/api/workspaces/{w}/jobs", json=job)
            assert r.status_code == 503 and "e2e maintenance" in r.json()["detail"], r.text
        # still no cross-workspace access while paused
        assert bob.post(f"/api/workspaces/{ws}/jobs", json=job).status_code in (403, 404)
    finally:
        r = admin.put("/api/admin/ops/admission", json={"paused": False})
        assert r.status_code == 200 and r.json()["paused"] is False
    r = alice.post(f"/api/workspaces/{ws}/jobs", json=job)
    assert r.status_code == 201, r.text  # admission is open again
    assert alice.post(f"/api/jobs/{r.json()['id']}/cancel").status_code == 200  # no model work needed

    # --- maintenance windows
    now = time.time()
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    r = admin.post(
        "/api/admin/ops/maintenance",
        json={"starts_at": iso(now), "ends_at": iso(now + 600), "reason": "e2e", "components": ["grafana"]},
    )
    assert r.status_code == 201, r.text
    win = r.json()
    assert win["active"] is True
    assert (
        admin.post(
            "/api/admin/ops/maintenance", json={"starts_at": iso(now), "ends_at": iso(now - 60)}
        ).status_code
        == 422
    )
    assert any(w["id"] == win["id"] for w in admin.get("/api/admin/ops/maintenance").json())
    assert admin.delete(f"/api/admin/ops/maintenance/{win['id']}").status_code == 204

    # --- optional alert webhook: private targets refused, URL and secret never returned, stored encrypted
    for bad in ("http://api:8000/api/health", "http://127.0.0.1:9/x", "http://169.254.169.254/latest"):
        r = admin.put("/api/admin/ops/alert-webhook", json={"enabled": True, "url": bad})
        assert r.status_code == 422, (bad, r.text)
    token = uuid.uuid4().hex
    url = f"https://93.184.215.14/hooks/{token}"
    r = admin.put("/api/admin/ops/alert-webhook", json={"enabled": False, "format": "chat", "url": url})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["url_set"] and out["signing_secret"].startswith("whsec_") and token not in str(out)
    got = admin.get("/api/admin/ops/alert-webhook").json()
    assert "signing_secret" not in got and token not in str(got) and got["format"] == "chat"
    with owner_db.begin() as c:
        row = c.execute(
            text("select value::text, secret_enc from system_settings where key = 'ops.alert_webhook'")
        ).one()
    assert token not in row[0] and row[1] and token.encode() not in bytes(row[1])
    assert admin.delete("/api/admin/ops/alert-webhook").status_code == 204
    assert admin.get("/api/admin/ops/alert-webhook").json()["url_set"] is False

    # --- restarts: protected services need explicit confirmation; then one real restart end to end
    r = admin.post("/api/admin/ops/restart", json={"service": "postgres"})
    assert r.status_code == 409
    assert admin.post("/api/admin/ops/restart", json={"service": "../etc"}).status_code == 422
    if RESTART_SERVICE:
        r = admin.post("/api/admin/ops/restart", json={"service": RESTART_SERVICE, "reason": "e2e test"})
        assert r.status_code == 202, r.text

        def restarted():
            acts = admin.get("/api/admin/ops/actions", params={"service": RESTART_SERVICE}).json()
            mine = [a for a in acts if a["reason"] == "e2e test" and a["result"] != "pending"]
            return mine[0] if mine else None

        act = wait_for(restarted, timeout=120)
        # 'rate_limited' if a previous run restarted it moments ago; anything else is a failure.
        assert act["result"] in ("restarted", "rate_limited"), act
        assert act["automatic"] is False
        with owner_db.begin() as c:
            n = c.execute(
                text("select count(*) from audit_log where action = 'ops.restart' and target_id = :s"),
                {"s": RESTART_SERVICE},
            ).scalar_one()
        assert n >= 1
