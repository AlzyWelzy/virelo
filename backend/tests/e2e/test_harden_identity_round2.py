# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: F811  (pytest fixtures imported from test_m1_flow and test_auth_sso_flow)
"""Identity hardening, round 2, against a running stack through Traefik: admin outbox bodies and setup links
only while email can't be sent, password reset revoking API keys, sign-in failures counted per address and
network, account deletion confirmed with a passkey or a fresh single sign-on, and turning off the
authenticator app racing the removal of the last passkey.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_harden_identity_round2.py

Accounts are throwaway e2e-*@<run domain> accounts (removed by the owner_db fixture). No installation-wide
setting is changed, and no email is sent: reset tokens are written to the database directly.
"""

from __future__ import annotations

import json
import secrets
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pyotp
import pytest
from sqlalchemy import text

from tests.e2e.test_auth import passkey_login, register_passkey
from tests.e2e.test_auth_sso_flow import World, ext, world  # noqa: F401  (fixture)
from tests.e2e.test_auth_sso_flow import make_user as sso_user
from tests.e2e.test_harden_identity import _clear_own_rate_limits, admin_login, login, make_user  # noqa: F401
from tests.e2e.test_m1_flow import DOMAIN, PW, client, owner_db, reset_rate_limits  # noqa: F401
from virelo.security.tokens import token_hash

PROVIDERS = ("smtp", "resend", "brevo", "ses_smtp")


# ---------------------------------------------------------------------------- 1. outbox bodies


def test_outbox_bodies_and_setup_links_only_while_email_cant_be_sent(owner_db):
    admin = admin_login(owner_db)
    configured = admin.get("/api/admin/settings/email").json().get("provider") in PROVIDERS
    if not configured:
        # Inviting queues an email only to the run's reserved example domain (nothing can be sent anyway).
        email = f"e2e-inv-{uuid.uuid4().hex[:8]}@{DOMAIN}"
        r = admin.post("/api/admin/users", json={"email": email, "name": "Invited"})
        assert r.status_code in (200, 201), r.text
        assert r.json()["setup_link"] and r.json()["emailed"] is False
        items = [m for m in admin.get("/api/admin/outbox?limit=50").json() if m["to"] == email]
        assert items and items[0]["body_hidden"] is False and "token=" in items[0]["body"]
        target = r.json()["id"]
    else:
        target = None
    for m in admin.get("/api/admin/outbox?limit=200").json():
        assert {"to", "subject", "status", "body", "body_hidden"} <= set(m)
        assert m["body_hidden"] is configured and (m["body"] is None) is configured
    # The audit log never carries the link: only metadata about the invitation.
    if target:
        rows = admin.get("/api/admin/audit?limit=200&action=admin.").json()
        mine = [a for a in rows if a["target_id"] == target]
        assert mine and "token" not in json.dumps(mine)


# ---------------------------------------------------------------------------- 2. reset revokes API keys


def _reset_token(db, uid: uuid.UUID) -> str:
    tok = secrets.token_urlsafe(32)
    with db.begin() as c:
        c.execute(
            text("""insert into email_tokens (id, user_id, purpose, expires_at)
                    values (:i, :u, 'reset_password', now() + interval '1 hour')"""),
            {"i": token_hash(tok), "u": uid},
        )
    return tok


def test_password_reset_revokes_api_keys(owner_db):
    email, uid, _ = make_user(owner_db, "rk")
    c = login(email)
    keys = [c.post("/api/auth/api-keys", json={"name": f"k{i}"}).json()["key"] for i in range(2)]
    for k in keys:
        assert client().get("/api/auth/me", headers={"Authorization": f"Bearer {k}"}).status_code == 200
    r = client().post(
        "/api/auth/password/reset", json={"token": _reset_token(owner_db, uid), "password": PW + "x"}
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "api_keys_revoked": 2}
    for k in keys:
        assert client().get("/api/auth/me", headers={"Authorization": f"Bearer {k}"}).status_code == 401
    assert c.get("/api/auth/me").status_code == 401  # sessions ended too
    with owner_db.begin() as db:
        details = db.execute(
            text("""select details from audit_log where action = 'auth.password_set' and actor_user_id = :u
                    order by id desc limit 1"""),
            {"u": uid},
        ).scalar_one()
    assert details["api_keys_revoked"] == 2 and details["sessions_ended"] is True


# ---------------------------------------------------------------------------- 3. sign-in failures


def _clear_login_counters(db_email: str, ips: list[str]) -> None:
    import redis

    from virelo.config import get_settings

    r = redis.from_url(get_settings().valkey_url, decode_responses=True)
    for k in r.scan_iter("rl:login-*", count=1000):
        if db_email in k or any(k.startswith(f"rl:login-ip:{ip}:") for ip in ips):
            r.delete(k)
    r.close()


def _attempt(email: str, pw: str, ip: str) -> int:
    # CF-Connecting-IP is how Virelo sees the client's address behind Cloudflare (docs/cloudflare-tunnel.md).
    return (
        client()
        .post("/api/auth/login", json={"email": email, "password": pw}, headers={"CF-Connecting-IP": ip})
        .status_code
    )


def test_failures_from_another_network_dont_lock_the_owner_out(owner_db):
    email, _, _ = make_user(owner_db, "lock")
    attacker, owner = "203.0.113.77", "198.51.100.77"
    try:
        codes = [_attempt(email, f"wrong-{i}-password", attacker) for i in range(11)]
        assert codes[:10] == [401] * 10 and codes[10] == 429, codes
        assert _attempt(email, PW, attacker) == 429  # that network stays blocked for 10 minutes
        assert _attempt(email, PW, owner) == 200  # the owner, elsewhere, still signs in
    finally:
        _clear_login_counters(email, [attacker, owner])


def test_slow_guessing_from_many_networks_hits_the_per_address_ceiling(owner_db):
    email, _, _ = make_user(owner_db, "ceil")
    ips = [f"203.0.113.{100 + i}" for i in range(6)]
    try:
        codes = [_attempt(email, "wrong-password-x", ips[i // 10]) for i in range(50)]
        assert codes == [401] * 50, codes
        assert _attempt(email, PW, ips[5]) == 429  # a fresh network, the right password: still 429
    finally:
        _clear_login_counters(email, ips)


# ---------------------------------------------------------------------------- 4. deletion re-authentication


def test_passkey_only_account_deletes_itself_with_a_passkey(owner_db):
    email, uid, _ = make_user(owner_db, "pkdel")
    a, _ = register_passkey(login(email))
    with owner_db.begin() as db:  # passkey-only from now on
        db.execute(text("update users set password_hash = null where id = :u"), {"u": uid})
    r, c = passkey_login(a)
    assert r.status_code == 200, r.text
    st = c.get("/api/account/deletion").json()
    assert st["reauth"] == {"password": False, "passkey": True, "totp": False, "sso_fresh": False}

    r = c.post("/api/account/deletion", json={"confirm": email})
    assert r.status_code == 400 and "passkey" in r.json()["detail"]
    # An assertion for another ceremony's challenge (passwordless sign-in) doesn't count.
    other = client().post("/api/auth/passkeys/login/options").json()["options"]
    c.post("/api/auth/passkeys/reauth/options")
    r = c.post("/api/account/deletion", json={"confirm": email, "passkey": a.get(other)})
    assert r.status_code == 400, r.text
    # Without asking for a challenge first, nothing to answer.
    assert (
        c.post("/api/account/deletion", json={"confirm": email, "passkey": a.get(other)}).status_code == 400
    )

    opts = c.post("/api/auth/passkeys/reauth/options")
    assert opts.status_code == 200, opts.text
    r = c.post("/api/account/deletion", json={"confirm": email, "passkey": a.get(opts.json()["options"])})
    assert r.status_code == 202, r.text
    assert c.get("/api/auth/me").status_code == 401
    with owner_db.begin() as db:
        reauth = db.execute(
            text("""select details->>'reauth' from audit_log where action = 'account.deletion_requested'
                    and actor_user_id = :u"""),
            {"u": uid},
        ).scalar_one()
    assert reauth == "passkey"


def test_reauth_options_need_a_passkey_and_a_full_session(owner_db):
    email, _, _ = make_user(owner_db, "pkno")
    c = login(email)
    assert c.post("/api/auth/passkeys/reauth/options").status_code == 400
    assert client().post("/api/auth/passkeys/reauth/options").status_code == 401


def test_password_still_needs_the_authenticator_code(owner_db):
    email, _, secret = make_user(owner_db, "pwtotp", totp=True)
    c = login(email, secret=secret)
    r = c.post("/api/account/deletion", json={"confirm": email, "password": PW})
    assert r.status_code == 400 and "authenticator" in r.json()["detail"]
    r = c.post("/api/account/deletion", json={"confirm": email, "password": "not-it-at-all"})
    assert r.status_code == 400 and "incorrect" in r.json()["detail"]
    # Signed in with a password, not single sign-on: leaving the password out isn't enough.
    r = c.post("/api/account/deletion", json={"confirm": email, "code": pyotp.TOTP(secret).now()})
    assert r.status_code == 400, r.text


async def test_sso_only_account_deletes_itself_after_a_fresh_sign_in(world: World):
    import redis.asyncio as aredis

    from virelo.config import get_settings

    email = f"e2e-ssodel-{uuid.uuid4().hex[:8]}@{DOMAIN}"
    uid = sso_user(world, email, password_hash=None)
    who = ext(email)
    async with world.client() as c:
        q = await world.sso(c, who)
        assert "sso_error" not in q, q
        st = (await c.get("/api/account/deletion")).json()
        assert st["reauth"]["password"] is False and st["reauth"]["sso_fresh"] is True
        # Once the five minutes are over (the mark expires), single sign-on no longer confirms it.
        sid = token_hash(c.cookies["virelo_session"])
        r = aredis.from_url(get_settings().valkey_url)
        await r.delete(f"authflow:sso-fresh:{sid}")
        await r.aclose()
        resp = await c.post("/api/account/deletion", json={"confirm": email})
        assert resp.status_code == 400, resp.text
        # Signing in again with the provider does.
        q = await world.sso(c, who)
        assert "sso_error" not in q, q
        resp = await c.post("/api/account/deletion", json={"confirm": email})
        assert resp.status_code == 202, resp.text
    row = world.row(
        """select details->>'reauth' r from audit_log where action = 'account.deletion_requested'
           and actor_user_id = :u""",
        u=uid,
    )
    assert row.r == "sso"


# ---------------------------------------------------------------------------- (b) second factors race


def _race_once(db) -> None:
    email, uid, secret = make_user(db, "race", superadmin=True, totp=True)
    c = login(email, secret=secret)
    _, pk = register_passkey(c)
    cookies = dict(c.cookies)
    code = pyotp.TOTP(secret).at(time.time() + 30)  # the sign-in used this step's code; codes work once

    def disable() -> int:
        with client() as x:
            x.cookies.update(cookies)
            return x.post("/api/auth/mfa/totp/disable", json={"code": code}).status_code

    def remove() -> int:
        with client() as x:
            x.cookies.update(cookies)
            return x.delete(f"/api/auth/passkeys/{pk['id']}").status_code

    with ThreadPoolExecutor(2) as pool:
        codes = [f.result() for f in [pool.submit(disable), pool.submit(remove)]]
    with db.begin() as c2:
        totp_on = c2.execute(text("select totp_enabled from users where id = :u"), {"u": uid}).scalar_one()
        passkeys = c2.execute(
            text("select count(*) from passkeys where user_id = :u"), {"u": uid}
        ).scalar_one()
    assert totp_on or passkeys, codes
    assert sorted(codes) != [200, 204] and (200 in codes or 204 in codes), codes


def test_totp_off_and_last_passkey_removal_at_once_keep_a_second_factor(owner_db):
    for _ in range(4):
        _race_once(owner_db)


@pytest.mark.parametrize("header", ["CF-Connecting-IP", "X-Real-IP"])
def test_audit_and_limits_use_the_same_client_address(owner_db, header):
    email, uid, _ = make_user(owner_db, "ip")
    ip = "192.0.2.55"
    try:
        r = client().post("/api/auth/login", json={"email": email, "password": PW}, headers={header: ip})
        assert r.status_code == 200, r.text
        with owner_db.begin() as db:
            seen = db.execute(
                text(
                    "select ip from audit_log where actor_user_id = :u and action = 'auth.login' order by id desc"
                ),
                {"u": uid},
            ).scalar()
        assert seen == ip
    finally:
        _clear_login_counters(email, [ip])
