# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: F811  (pytest fixtures imported from test_m1_flow)
"""Hardening probes for identity, part 2: sessions before MFA, cookies, repeated sign-ups, workspace
deletion and its stored files, comments and notifications across workspaces, invitations after confirming
an address, account deletion and admin purges.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_harden_identity_data.py
"""

from __future__ import annotations

import asyncio
import time
import uuid

import httpx
import pyotp
from sqlalchemy import text

from tests.e2e.test_harden_identity import (  # noqa: F401  (fixtures and helpers)
    _clear_own_rate_limits,
    admin_login,
    login,
    make_user,
    personal_ws,
)
from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    DOMAIN,
    PW,
    client,
    outbox_token,
    owner_db,
    reset_rate_limits,
)


def test_session_waiting_for_mfa_learns_nothing(owner_db):
    email, _, secret = make_user(owner_db, "premfa", totp=True)
    full = login(email, secret=secret)  # creates the personal workspace
    assert full.get("/api/auth/me").json()["workspaces"]
    c = client()
    assert c.post("/api/auth/login", json={"email": email, "password": PW}).json()["mfa_required"]
    me = c.get("/api/auth/me").json()
    assert me["mfa_verified"] is False and me["workspaces"] == [], me
    for path in ("/api/workspaces", "/api/auth/api-keys", "/api/auth/sessions", "/api/notifications"):
        assert c.get(path).status_code == 401, path
    next_code = pyotp.TOTP(secret).at(time.time() + 30)  # the current one was used by `full`
    assert c.post("/api/auth/login/mfa", json={"code": next_code}).status_code == 200
    assert c.get("/api/auth/me").json()["workspaces"]


def test_session_cookie_flags(owner_db):
    email, _, _ = make_user(owner_db, "cookie")
    r = client().post("/api/auth/login", json={"email": email, "password": PW})
    cookie = r.headers["set-cookie"].lower()
    for flag in ("httponly", "samesite=lax", "secure", "path=/"):
        assert flag in cookie, cookie


def test_signing_up_again_after_the_link_expired_sends_a_new_one(owner_db):
    email = f"e2e-again-{uuid.uuid4().hex[:8]}@{DOMAIN}"
    c = client()
    assert c.post("/api/auth/signup", json={"email": email, "password": PW}).status_code == 201
    first = outbox_token(owner_db, email, "/verify-email")
    # While the first link is valid, signing up again sends nothing and keeps the password.
    assert c.post("/api/auth/signup", json={"email": email, "password": PW + "-other"}).status_code == 201
    assert outbox_token(owner_db, email, "/verify-email") == first
    with owner_db.begin() as db:
        db.execute(
            text(
                "update email_tokens set expires_at = now() - interval '1 minute'"
                " where user_id = (select id from users where email = :e)"
            ),
            {"e": email},
        )
    assert c.post("/api/auth/verify-email", json={"token": first}).status_code == 400
    assert c.post("/api/auth/signup", json={"email": email, "password": PW + "-new"}).status_code == 201
    second = outbox_token(owner_db, email, "/verify-email")
    assert second != first
    assert c.post("/api/auth/verify-email", json={"token": second}).json()["status"] in (
        "pending_approval",
        "active",
    )
    with owner_db.begin() as db:
        assert db.execute(text("select count(*) from users where email = :e"), {"e": email}).scalar_one() == 1


def test_deleting_a_workspace_deletes_its_files(owner_db):
    from virelo.services import storage

    c = login(make_user(owner_db, "wsdel")[0])
    ws = c.post("/api/workspaces", json={"name": "to delete"}).json()["id"]
    r = c.post(f"/api/workspaces/{ws}/assets", files={"file": ("note.txt", b"hello e2e", "text/plain")})
    assert r.status_code == 201, r.text
    with owner_db.begin() as db:
        key = db.execute(
            text("select storage_key from assets where id = :i"), {"i": r.json()["id"]}
        ).scalar_one()
    assert asyncio.run(storage.get_bytes(key)) == b"hello e2e"
    assert c.delete(f"/api/workspaces/{ws}").status_code == 204
    assert c.get(f"/api/workspaces/{ws}").status_code == 404
    try:
        asyncio.run(storage.get_bytes(key))
        still_there = True
    except Exception:
        still_there = False
    if still_there:  # don't leave it behind ourselves
        asyncio.run(storage.delete(key))
    assert not still_there, "the file of a deleted workspace stayed in object storage"


def test_comments_and_notifications_stay_in_their_workspace(owner_db):
    alice = login(make_user(owner_db, "calice")[0])
    bob_email, bob_id, _ = make_user(owner_db, "cbob")
    bob = login(bob_email)
    ws = personal_ws(alice)
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={"title": "Private plan"}).json()["id"]
    for method, path, body in (
        ("GET", f"/api/comments?target_type=conversation&target_id={conv}", None),
        ("GET", f"/api/comments/counts?target_type=conversation&target_id={conv}", None),
        ("POST", "/api/comments", {"target_type": "conversation", "target_id": conv, "body": "hi"}),
        ("GET", f"/api/conversations/{conv}", None),
    ):
        r = bob.request(method, path, json=body)
        assert r.status_code == 404, (path, r.status_code)
    # Mentioning a non-member notifies nobody (and doesn't leak the title to them).
    r = alice.post(
        "/api/comments",
        json={"target_type": "conversation", "target_id": conv, "body": f"hey @[Bob]({bob_id})"},
    )
    assert r.status_code == 201 and r.json()["mentions"] == []
    assert not any("Private plan" in n["title"] for n in bob.get("/api/notifications").json()["items"])
    c = alice.post("/api/comments", json={"target_type": "conversation", "target_id": conv, "body": "mine"})
    cid = c.json()["id"]
    assert bob.patch(f"/api/comments/{cid}", json={"body": "x"}).status_code == 404
    assert bob.delete(f"/api/comments/{cid}").status_code == 404
    assert (
        alice.post(
            "/api/comments", json={"target_type": "conversation", "target_id": conv, "body": "   "}
        ).status_code
        == 422
    )
    # Someone else's notification can't be read, marked or deleted.
    n = alice.get("/api/notifications").json()["items"]
    if n:
        assert bob.post(f"/api/notifications/{n[0]['id']}/read").status_code == 404
        assert bob.delete(f"/api/notifications/{n[0]['id']}").status_code in (204, 404)
        assert any(x["id"] == n[0]["id"] for x in alice.get("/api/notifications").json()["items"])


def test_password_reset_confirms_an_address_so_invitations_work(owner_db):
    owner = login(make_user(owner_db, "invown3")[0])
    ws = owner.post("/api/workspaces", json={"name": "team"}).json()["id"]
    email, _, _ = make_user(owner_db, "unconf", verified=False)
    inv = owner.post(f"/api/workspaces/{ws}/invitations", json={"email": email}).json()["id"]
    u = login(email)
    assert u.get("/api/me/invitations").json() == []
    assert u.post(f"/api/invitations/{inv}/accept").status_code == 403
    c = client()
    assert c.post("/api/auth/password/forgot", json={"email": email}).status_code == 200
    token = outbox_token(owner_db, email, "/reset-password")
    assert c.post("/api/auth/password/reset", json={"token": token, "password": PW + "-r"}).status_code == 200
    u = login(email, PW + "-r")
    assert [i["id"] for i in u.get("/api/me/invitations").json()] == [inv]
    assert u.post(f"/api/invitations/{inv}/accept").status_code == 200


def test_account_deletion_guards(owner_db):
    email, uid, _ = make_user(owner_db, "delme")
    c = login(email)
    key = c.post("/api/auth/api-keys", json={"name": "k"}).json()["key"]
    k = httpx.Client(base_url=c.base_url, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    assert k.post("/api/account/deletion", json={"password": PW, "confirm": email}).status_code == 403
    assert (
        c.post("/api/account/deletion", json={"password": PW, "confirm": "someone@else.org"}).status_code
        == 400
    )
    assert (
        c.post("/api/account/deletion", json={"password": PW, "confirm": f"  {email.upper()} "}).status_code
        == 202
    )
    assert c.get("/api/auth/me").status_code == 401
    assert k.get("/api/auth/me").status_code == 401
    # Signing in during the grace period cancels it.
    r = client().post("/api/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200 and r.json().get("deletion_cancelled") is True
    admin = admin_login(owner_db)
    me = admin.get("/api/auth/me").json()["user"]["id"]
    assert (
        admin.post(f"/api/admin/account-deletions/{me}/purge", json={"confirm_email": "x"}).status_code == 400
    )
    r = admin.post(f"/api/admin/account-deletions/{uid}/purge", json={"confirm_email": "wrong@example.com"})
    assert r.status_code == 400
    assert (
        admin.post(
            f"/api/admin/account-deletions/{uuid.uuid4()}/purge", json={"confirm_email": "x"}
        ).status_code
        == 404
    )
