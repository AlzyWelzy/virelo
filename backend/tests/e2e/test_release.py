# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end checks for the release-hardening changes, against a running stack through Traefik.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_release.py

- readiness covers object storage;
- a model left "queued" with no install job behind it is reset when the catalog syncs;
- the upload size limit (VIRELO_MAX_UPLOAD_BYTES, passed through compose) is enforced;
- isolation: an ordinary user cannot reach the model admin API or another workspace's jobs and uploads.

Nothing is downloaded: the install endpoint is only exercised where it is refused.
"""

from __future__ import annotations

import pyotp
from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from virelo.config import get_settings


def _admin(db):
    email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def test_readiness_checks_object_storage():
    r = client().get("/api/health/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["checks"]["storage"] == "ok", body


def test_stale_queued_model_is_reset_on_sync(owner_db):  # noqa: F811
    admin = _admin(owner_db)
    models = admin.get("/api/admin/models", params={"sync": "true"}).json()
    candidates = [m for m in models if m["status"] in ("available", "failed")]
    # On a server with every model installed, borrow the upscaler for a moment (put back below): its files stay,
    # so the sync may also find it installed again.
    candidates = candidates or [m for m in models if m["status"] == "installed" and m["task"] == "upscale"]
    assert candidates, models
    target = candidates[0]
    with owner_db.begin() as c:
        active = c.execute(
            text(
                "select count(*) from jobs where kind = 'models.install' and status in ('queued', 'running') "
                "and input->>'model_id' = :m"
            ),
            {"m": target["id"]},
        ).scalar_one()
        assert active == 0
        # What an install that never got a job used to leave behind: "queued" forever.
        c.execute(
            text(
                "update ai_models set status = 'queued', error = '', updated_at = now() - interval '1 hour' where id = :m"
            ),
            {"m": target["id"]},
        )
    try:
        # Still in the grace period's past, with no job: the sync must reset it.
        after = {m["id"]: m for m in admin.get("/api/admin/models", params={"sync": "true"}).json()}
        m = after[target["id"]]
        assert m["status"] in ("failed", "installed"), m
        if m["status"] == "failed":
            assert "Start it again" in m["error"]
        # A model being installed is refused again with 409, not double-queued.
        with owner_db.begin() as c:
            c.execute(
                text("update ai_models set status = 'downloading', updated_at = now() where id = :m"),
                {"m": target["id"]},
            )
        assert admin.post(f"/api/admin/models/{target['id']}/install").status_code == 409
    finally:
        with owner_db.begin() as c:
            c.execute(
                text("update ai_models set status = :s, error = :e where id = :m"),
                {"s": target["status"], "e": target["error"], "m": target["id"]},
            )


def test_upload_limit_and_isolation(owner_db):  # noqa: F811
    admin = _admin(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]

    limit = get_settings().max_upload_bytes
    r = alice.post(f"/api/workspaces/{ws}/uploads", json={"name": "big.bin", "size_bytes": limit + 1})
    assert r.status_code == 413, r.text
    r = alice.post(f"/api/workspaces/{ws}/uploads", json={"name": "small.txt", "size_bytes": 10})
    assert r.status_code == 201, r.text
    upload_id = r.json()["id"]

    # Ordinary users never reach the model administration API.
    assert alice.get("/api/admin/models").status_code == 403
    assert alice.post("/api/admin/models/bge-m3/install").status_code == 403
    # Another user's workspace, jobs and uploads do not exist for bob.
    assert bob.get(f"/api/workspaces/{ws}/jobs").status_code == 404
    assert bob.get(f"/api/uploads/{upload_id}").status_code == 404
    assert bob.post(f"/api/workspaces/{ws}/uploads", json={"name": "x", "size_bytes": 10}).status_code == 404
    with owner_db.begin() as c:
        c.execute(text("delete from uploads where id = :u"), {"u": upload_id})
