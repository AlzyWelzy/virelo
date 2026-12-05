# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: F811  (pytest fixtures imported from test_m1_flow)
"""Hardening probes for identity: sign-up, sign-in, sessions, MFA, API keys, workspaces and roles,
invitations and the admin console, against a running stack through Traefik.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_harden_identity.py

Every account is a throwaway e2e-*@example.com account (removed by the owner_db fixture). Installation-wide
settings that a test changes are restored in a finally block.
"""

from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pyotp
import pytest
from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    DOMAIN,
    PW,
    client,
    make_admin,
    outbox_token,
    owner_db,
    reset_rate_limits,
)
from virelo.security import crypto
from virelo.security.passwords import hash_password

# ---------------------------------------------------------------------------- helpers


@pytest.fixture(autouse=True)
def _clear_own_rate_limits():
    """Sign-up and reset limits are per IP; clear only the counters of this test container's addresses and
    of e2e accounts, so real users' counters stay as they are."""
    import socket

    import redis

    from virelo.config import get_settings

    ips = {ai[4][0] for ai in socket.getaddrinfo(socket.gethostname(), None)}
    r = redis.from_url(get_settings().valkey_url, decode_responses=True)
    for k in r.scan_iter("rl:*", count=1000):
        if "e2e-" in k or any(f":{ip}:" in k for ip in ips):
            r.delete(k)
    r.close()
    yield


def make_user(
    db,
    name: str,
    *,
    status: str = "active",
    verified: bool = True,
    superadmin: bool = False,
    totp: bool = False,
    password: str | None = PW,
) -> tuple[str, uuid.UUID, str | None]:
    """Insert an account directly (sign-up is rate limited per IP). Returns (email, id, totp secret)."""
    email = f"e2e-{name}-{uuid.uuid4().hex[:8]}@{DOMAIN}"
    uid = uuid.uuid4()
    secret = pyotp.random_base32() if totp else None
    with db.begin() as c:
        c.execute(
            text("""insert into users (id, email, name, password_hash, status, is_superadmin, totp_enabled,
                          totp_secret_enc, quotas, signup_note, email_verified_at)
                    values (:id, :e, :n, :pw, :st, :sa, :te, :t, '{}', '',
                            case when :v then now() else null end)"""),
            {
                "id": uid,
                "e": email,
                "n": name,
                "pw": hash_password(password) if password else None,
                "st": status,
                "sa": superadmin,
                "te": totp,
                "t": crypto.encrypt(secret, f"totp:{uid}") if secret else None,
                "v": verified,
            },
        )
    return email, uid, secret


def login(email: str, password: str = PW, secret: str | None = None) -> httpx.Client:
    c = client()
    r = c.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    if secret:
        r = c.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()})
        assert r.status_code == 200, r.text
    return c


def admin_login(db) -> httpx.Client:
    email, secret = make_admin(db)
    return login(email, secret=secret)


def personal_ws(c: httpx.Client) -> str:
    return c.get("/api/auth/me").json()["workspaces"][0]["id"]


def workspace_with(db, owner: httpx.Client, roles: dict[str, str]) -> tuple[str, dict[str, httpx.Client]]:
    """A new workspace of `owner`, with one fresh member per requested role name -> role."""
    ws = owner.post("/api/workspaces", json={"name": f"e2e {uuid.uuid4().hex[:6]}"}).json()["id"]
    out: dict[str, httpx.Client] = {}
    for label, role in roles.items():
        email, _, _ = make_user(db, label)
        c = login(email)
        r = owner.post(f"/api/workspaces/{ws}/members", json={"email": email, "role": role})
        assert r.status_code == 201, r.text
        out[label] = c
        out[label + "_id"] = r.json()["user_id"]  # type: ignore[assignment]
    return ws, out


def user_count(db, email: str) -> int:
    with db.begin() as c:
        return c.execute(
            text("select count(*) from users where lower(email) = lower(:e)"), {"e": email}
        ).scalar_one()


# ---------------------------------------------------------------------------- sign-up


def test_signup_email_variants_never_create_a_second_account(owner_db):
    email, _, _ = make_user(owner_db, "dup")
    c = client()
    for variant in (email.upper(), f"  {email}  ", email.replace("@", "@").title()):
        r = c.post("/api/auth/signup", json={"email": variant, "password": PW, "name": "x"})
        assert r.status_code in (201, 422), r.text
        if r.status_code == 201:
            assert r.json() == {"status": "check_email"}
    assert user_count(owner_db, email) == 1


def test_signup_input_limits_are_clear_4xx(owner_db):
    c = client()
    base = f"e2e-lim-{uuid.uuid4().hex[:6]}@{DOMAIN}"
    r = c.post("/api/auth/signup", json={"email": base, "password": PW, "name": "n" * 201})
    assert r.status_code == 422
    t0 = time.monotonic()
    r = c.post("/api/auth/signup", json={"email": base, "password": "p" * 1_000_000})
    assert r.status_code in (400, 413, 422) and time.monotonic() - t0 < 5
    r = c.post("/api/auth/signup", json={"email": "e2e-" + "a" * 400 + f"@{DOMAIN}", "password": PW})
    assert r.status_code == 422


def test_login_with_a_huge_password_is_cheap_and_refused(owner_db):
    email, _, _ = make_user(owner_db, "hugepw")
    c = client()
    t0 = time.monotonic()
    r = c.post("/api/auth/login", json={"email": email, "password": "p" * 1_000_000})
    assert r.status_code in (400, 401, 413, 422), r.text
    assert time.monotonic() - t0 < 5


def test_login_of_accounts_in_every_state(owner_db):
    for st, code in (
        ("pending_verification", "email_unverified"),
        ("pending_approval", "pending_approval"),
        ("suspended", "suspended"),
        ("rejected", "rejected"),
    ):
        email, _, _ = make_user(
            owner_db, st.replace("_", ""), status=st, verified=st != "pending_verification"
        )
        r = client().post("/api/auth/login", json={"email": email, "password": PW})
        assert r.status_code == 403 and r.json()["detail"]["code"] == code, (st, r.text)
        # A wrong password never reveals the state.
        r = client().post("/api/auth/login", json={"email": email, "password": PW + "x"})
        assert r.status_code == 401


def test_verify_email_token_is_single_use(owner_db):
    email = f"e2e-verify-{uuid.uuid4().hex[:8]}@{DOMAIN}"
    c = client()
    assert c.post("/api/auth/signup", json={"email": email, "password": PW}).status_code == 201
    token = outbox_token(owner_db, email, "/verify-email")
    assert c.post("/api/auth/verify-email", json={"token": token}).status_code == 200
    assert c.post("/api/auth/verify-email", json={"token": token}).status_code == 400
    assert c.post("/api/auth/verify-email", json={"token": ""}).status_code == 400


# ---------------------------------------------------------------------------- password reset and change


def test_forgot_password_does_not_reveal_accounts(owner_db):
    email, _, _ = make_user(owner_db, "forgot")
    c = client()
    a = c.post("/api/auth/password/forgot", json={"email": email})
    b = c.post("/api/auth/password/forgot", json={"email": f"e2e-nobody-{uuid.uuid4().hex[:6]}@{DOMAIN}"})
    assert a.status_code == b.status_code == 200 and a.json() == b.json()


def test_reset_token_single_use_and_ends_sessions(owner_db):
    email, _, _ = make_user(owner_db, "reset")
    old = login(email)
    c = client()
    assert c.post("/api/auth/password/forgot", json={"email": email}).status_code == 200
    token = outbox_token(owner_db, email, "/reset-password")
    new_pw = PW + "-new"
    assert c.post("/api/auth/password/reset", json={"token": token, "password": new_pw}).status_code == 200
    assert c.post("/api/auth/password/reset", json={"token": token, "password": new_pw}).status_code == 400
    assert old.get("/api/auth/me").status_code == 401
    assert client().post("/api/auth/login", json={"email": email, "password": PW}).status_code == 401
    login(email, new_pw)


def test_change_password_with_an_api_key_is_refused_cleanly(owner_db):
    email, _, _ = make_user(owner_db, "pwkey")
    c = login(email)
    key = c.post("/api/auth/api-keys", json={"name": "k"}).json()["key"]
    k = httpx.Client(base_url=c.base_url, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    r = k.post("/api/auth/password/change", json={"current_password": PW, "new_password": PW + "-2"})
    assert r.status_code in (400, 403), r.text  # was a 500 (no session)


def test_guessing_the_current_password_is_limited(owner_db):
    c = login(make_user(owner_db, "pwguess")[0])
    codes = [
        c.post(
            "/api/auth/password/change",
            json={"current_password": f"wrong-{i}-xxxx", "new_password": PW + "-n"},
        ).status_code
        for i in range(11)
    ]
    assert codes[-1] == 429 and set(codes[:10]) == {400}, codes


def test_change_password_ends_other_sessions_only(owner_db):
    email, _, _ = make_user(owner_db, "chpw")
    a, b = login(email), login(email)
    r = a.post("/api/auth/password/change", json={"current_password": PW, "new_password": PW + "-2"})
    assert r.status_code == 200
    assert a.get("/api/auth/me").status_code == 200
    assert b.get("/api/auth/me").status_code == 401


# ---------------------------------------------------------------------------- sessions


def test_logout_and_revoke_others(owner_db):
    email, _, _ = make_user(owner_db, "sess")
    a, b = login(email), login(email)
    cookie = a.cookies["virelo_session"]
    assert a.post("/api/auth/logout").status_code == 200
    stale = client()
    stale.cookies.set("virelo_session", cookie)
    assert stale.get("/api/auth/me").status_code == 401
    c = login(email)
    assert c.post("/api/auth/sessions/revoke-others").status_code == 200
    assert b.get("/api/auth/me").status_code == 401 and c.get("/api/auth/me").status_code == 200


def test_cross_site_origin_is_refused_on_state_changes(owner_db):
    email, _, _ = make_user(owner_db, "csrf")
    c = login(email)
    ws = personal_ws(c)
    evil = {"Origin": "https://evil.example"}
    for method, path, body in (
        ("POST", "/api/auth/logout", None),
        ("POST", "/api/auth/api-keys", {"name": "x"}),
        ("POST", "/api/auth/password/change", {"current_password": PW, "new_password": PW + "-z"}),
        ("POST", "/api/auth/sessions/revoke-others", None),
        ("PATCH", f"/api/workspaces/{ws}", {"name": "pwned"}),
        ("POST", f"/api/workspaces/{ws}/invitations", {"email": f"e2e-x@{DOMAIN}"}),
        ("POST", "/api/auth/login", {"email": email, "password": PW}),
        ("POST", "/api/auth/signup", {"email": f"e2e-csrf2@{DOMAIN}", "password": PW}),
        ("POST", "/api/account/deletion", {"password": PW, "confirm": email}),
    ):
        r = c.request(method, path, json=body, headers=evil)
        assert r.status_code == 403, (path, r.status_code, r.text)
    assert c.get("/api/auth/me").status_code == 200


# ---------------------------------------------------------------------------- MFA


def test_totp_code_cannot_be_replayed(owner_db):
    email, _, secret = make_user(owner_db, "replay", totp=True)
    code = pyotp.TOTP(secret).now()
    a = client()
    assert a.post("/api/auth/login", json={"email": email, "password": PW}).json()["mfa_required"]
    assert a.post("/api/auth/login/mfa", json={"code": code}).status_code == 200
    b = client()
    assert b.post("/api/auth/login", json={"email": email, "password": PW}).json()["mfa_required"]
    r = b.post("/api/auth/login/mfa", json={"code": code})
    assert r.status_code == 401, "a TOTP code that was already used must not work again"


def test_wrong_totp_codes_are_limited(owner_db):
    email, _, _ = make_user(owner_db, "lock", totp=True)
    c = client()
    c.post("/api/auth/login", json={"email": email, "password": PW})
    codes = [c.post("/api/auth/login/mfa", json={"code": "000000"}).status_code for _ in range(9)]
    assert codes[-1] == 429 and set(codes[:8]) <= {401}


def test_totp_setup_twice_and_mfa_endpoints_need_a_session(owner_db):
    email, _, _ = make_user(owner_db, "mfa2")
    c = login(email)
    s1 = c.post("/api/auth/mfa/totp/setup").json()["secret"]
    assert c.post("/api/auth/mfa/totp/enable", json={"code": pyotp.TOTP(s1).now()}).status_code == 200
    assert c.post("/api/auth/mfa/totp/setup").status_code == 400
    # An API key can't be used to turn MFA off.
    key = c.post("/api/auth/api-keys", json={"name": "k"}).json()["key"]
    k = httpx.Client(base_url=c.base_url, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    r = k.post("/api/auth/mfa/totp/disable", json={"code": pyotp.TOTP(s1).at(time.time() + 30)})
    assert r.status_code in (401, 403), r.text


def test_admin_without_mfa_is_blocked(owner_db):
    email, _, _ = make_user(owner_db, "nomfaadmin", superadmin=True)
    c = login(email)
    r = c.get("/api/admin/overview")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_setup_required"


# ---------------------------------------------------------------------------- API keys


def _key_client(c: httpx.Client, key: str) -> httpx.Client:
    return httpx.Client(base_url=c.base_url, headers={"Authorization": f"Bearer {key}"}, timeout=30)


def test_api_keys_lifecycle(owner_db):
    email, uid, _ = make_user(owner_db, "keys")
    c = login(email)
    r = c.post("/api/auth/api-keys", json={"name": "ci"})
    assert r.status_code == 201
    key, kid = r.json()["key"], r.json()["id"]
    assert all("key" not in k for k in c.get("/api/auth/api-keys").json())
    k = _key_client(c, key)
    assert k.get("/api/auth/me").status_code == 200
    assert k.post("/api/auth/api-keys", json={"name": "child"}).status_code == 403
    assert k.get("/api/admin/overview").status_code == 403
    # Whitespace-only names are refused.
    assert c.post("/api/auth/api-keys", json={"name": "   "}).status_code == 422
    # Suspended owner: the key stops working.
    with owner_db.begin() as db:
        db.execute(text("update users set status = 'suspended' where id = :i"), {"i": uid})
    assert k.get("/api/auth/me").status_code == 401
    with owner_db.begin() as db:
        db.execute(text("update users set status = 'active' where id = :i"), {"i": uid})
    assert c.delete(f"/api/auth/api-keys/{kid}").status_code == 204
    assert k.get("/api/auth/me").status_code == 401
    assert _key_client(c, "vk_" + "x" * 43).get("/api/auth/me").status_code == 401


def test_suspending_a_user_revokes_their_api_keys(owner_db):
    admin = admin_login(owner_db)
    email, uid, _ = make_user(owner_db, "suskey")
    c = login(email)
    key = c.post("/api/auth/api-keys", json={"name": "k"}).json()["key"]
    assert admin.post(f"/api/admin/users/{uid}/suspend").status_code == 200
    assert admin.post(f"/api/admin/users/{uid}/reactivate").status_code == 200
    # Reactivation must not silently bring back keys and sessions from before the suspension.
    assert _key_client(c, key).get("/api/auth/me").status_code == 401
    assert c.get("/api/auth/me").status_code == 401


# ---------------------------------------------------------------------------- workspaces and roles


def test_role_matrix_on_workspace_routes(owner_db):
    o_email, _, _ = make_user(owner_db, "wsowner")
    owner = login(o_email)
    ws, m = workspace_with(owner_db, owner, {"admin": "admin", "member": "member", "viewer": "viewer"})
    stranger = login(make_user(owner_db, "stranger")[0])
    target_email = make_user(owner_db, "target")[0]
    # Non-members get 404 everywhere.
    for method, path, body in (
        ("GET", f"/api/workspaces/{ws}", None),
        ("PATCH", f"/api/workspaces/{ws}", {"name": "x"}),
        ("DELETE", f"/api/workspaces/{ws}", None),
        ("GET", f"/api/workspaces/{ws}/members", None),
        ("POST", f"/api/workspaces/{ws}/members", {"email": target_email}),
        ("GET", f"/api/workspaces/{ws}/invitations", None),
        ("POST", f"/api/workspaces/{ws}/invitations", {"email": target_email}),
        ("GET", f"/api/workspaces/{ws}/home", None),
        ("GET", f"/api/workspaces/{ws}/retention", None),
        ("PUT", f"/api/workspaces/{ws}/retention", {"conversation_days": 5}),
        ("GET", f"/api/workspaces/{ws}/mentionable", None),
        ("GET", f"/api/workspaces/{ws}/exports", None),
        ("POST", f"/api/workspaces/{ws}/export", None),
    ):
        r = stranger.request(method, path, json=body)
        assert r.status_code == 404, (method, path, r.status_code)
    # Viewers and members can't manage.
    for who in ("viewer", "member"):
        c = m[who]
        assert c.patch(f"/api/workspaces/{ws}", json={"name": "x"}).status_code == 403
        assert c.delete(f"/api/workspaces/{ws}").status_code == 403
        assert c.post(f"/api/workspaces/{ws}/members", json={"email": target_email}).status_code == 403
        assert c.post(f"/api/workspaces/{ws}/invitations", json={"email": target_email}).status_code == 403
        assert c.put(f"/api/workspaces/{ws}/retention", json={"conversation_days": 5}).status_code == 403
        assert (
            c.patch(f"/api/workspaces/{ws}/members/{m['admin_id']}", json={"role": "viewer"}).status_code
            == 403
        )
        assert c.delete(f"/api/workspaces/{ws}/members/{m['admin_id']}").status_code == 403
    # Nobody but an owner promotes to owner, including themselves.
    for who in ("viewer", "member", "admin"):
        r = m[who].patch(f"/api/workspaces/{ws}/members/{m[who + '_id']}", json={"role": "owner"})
        assert r.status_code == 403, who
    assert m["admin"].delete(f"/api/workspaces/{ws}").status_code == 403


def test_admin_cannot_demote_or_remove_an_owner(owner_db):
    o_email, o_id, _ = make_user(owner_db, "own1")
    owner = login(o_email)
    ws, m = workspace_with(owner_db, owner, {"owner2": "owner", "admin": "admin"})
    # With two owners the last-owner rule doesn't stop it; the admin's role must.
    r = m["admin"].patch(f"/api/workspaces/{ws}/members/{o_id}", json={"role": "viewer"})
    assert r.status_code == 403, r.text
    r = m["admin"].delete(f"/api/workspaces/{ws}/members/{o_id}")
    assert r.status_code == 403, r.text
    roles = {x["user_id"]: x["role"] for x in owner.get(f"/api/workspaces/{ws}/members").json()}
    assert roles[str(o_id)] == "owner"


def test_last_owner_rules(owner_db):
    o_email, o_id, _ = make_user(owner_db, "lastown")
    owner = login(o_email)
    ws = owner.post("/api/workspaces", json={"name": "solo"}).json()["id"]
    assert owner.patch(f"/api/workspaces/{ws}/members/{o_id}", json={"role": "member"}).status_code == 400
    assert owner.delete(f"/api/workspaces/{ws}/members/{o_id}").status_code == 400
    email2, _, _ = make_user(owner_db, "dupmember")
    assert owner.post(f"/api/workspaces/{ws}/members", json={"email": email2}).status_code == 201
    assert owner.post(f"/api/workspaces/{ws}/members", json={"email": email2.upper()}).status_code == 409


def test_two_owners_demoting_each_other_at_once_keep_one_owner(owner_db):
    a_email, a_id, _ = make_user(owner_db, "race1")
    a = login(a_email)
    ws, m = workspace_with(owner_db, a, {"b": "owner"})
    b, b_id = m["b"], m["b_id"]
    for _ in range(3):
        with ThreadPoolExecutor(2) as ex:
            f1 = ex.submit(a.patch, f"/api/workspaces/{ws}/members/{b_id}", json={"role": "member"})
            f2 = ex.submit(b.patch, f"/api/workspaces/{ws}/members/{a_id}", json={"role": "member"})
            codes = sorted([f1.result().status_code, f2.result().status_code])
        with owner_db.begin() as db:
            owners = db.execute(
                text("select count(*) from workspace_members where workspace_id = :w and role = 'owner'"),
                {"w": ws},
            ).scalar_one()
        assert owners >= 1, codes
        assert 500 not in codes
        # put both back to owner
        with owner_db.begin() as db:
            db.execute(text("update workspace_members set role = 'owner' where workspace_id = :w"), {"w": ws})


def test_workspace_names_are_checked(owner_db):
    c = login(make_user(owner_db, "wsname")[0])
    assert c.post("/api/workspaces", json={"name": "   "}).status_code == 422
    assert c.post("/api/workspaces", json={"name": "x" * 201}).status_code == 422
    ws = personal_ws(c)
    assert c.patch(f"/api/workspaces/{ws}", json={"name": " \t "}).status_code == 422
    assert c.patch(f"/api/workspaces/{ws}", json={"name": "Équipe 🚀 名前"}).status_code == 200


# ---------------------------------------------------------------------------- invitations


def test_invitation_edge_cases(owner_db):
    o_email, _, _ = make_user(owner_db, "invowner")
    owner = login(o_email)
    ws, m = workspace_with(owner_db, owner, {"admin": "admin"})
    # inviting yourself or an existing member
    assert owner.post(f"/api/workspaces/{ws}/invitations", json={"email": o_email}).status_code == 409
    # an admin can't invite an owner
    inv_email, _, _ = make_user(owner_db, "invitee")
    r = m["admin"].post(f"/api/workspaces/{ws}/invitations", json={"email": inv_email, "role": "owner"})
    assert r.status_code == 403
    r = owner.post(f"/api/workspaces/{ws}/invitations", json={"email": inv_email, "role": "viewer"})
    assert r.status_code == 201
    inv = r.json()["id"]
    assert (
        owner.post(f"/api/workspaces/{ws}/invitations", json={"email": inv_email.upper()}).status_code == 409
    )
    # someone else can't accept it
    other = login(make_user(owner_db, "notinvitee")[0])
    assert other.post(f"/api/invitations/{inv}/accept").status_code == 404
    invitee = login(inv_email)
    with ThreadPoolExecutor(3) as ex:
        codes = sorted(
            f.result().status_code
            for f in [ex.submit(invitee.post, f"/api/invitations/{inv}/accept") for _ in range(3)]
        )
    assert codes[0] == 200 and 500 not in codes, codes
    assert invitee.post(f"/api/invitations/{inv}/accept").status_code == 409
    me = invitee.get("/api/auth/me").json()["workspaces"]
    assert [w["role"] for w in me if w["id"] == ws] == ["viewer"]
    # revoked invitations can't be accepted
    inv2_email, _, _ = make_user(owner_db, "invitee2")
    inv2 = owner.post(f"/api/workspaces/{ws}/invitations", json={"email": inv2_email}).json()["id"]
    assert owner.delete(f"/api/invitations/{inv2}").status_code == 204
    assert login(inv2_email).post(f"/api/invitations/{inv2}/accept").status_code == 409


def test_invitation_needs_a_confirmed_address(owner_db):
    """An account whose address was never confirmed (approved directly by an administrator) doesn't prove it
    owns the address, so it must not pick up invitations sent to that address."""
    o_email, _, _ = make_user(owner_db, "invown2")
    owner = login(o_email)
    ws = owner.post("/api/workspaces", json={"name": "secret team"}).json()["id"]
    squat_email, _, _ = make_user(owner_db, "squatter", verified=False)
    inv = owner.post(f"/api/workspaces/{ws}/invitations", json={"email": squat_email}).json()["id"]
    squatter = login(squat_email)
    r = squatter.post(f"/api/invitations/{inv}/accept")
    assert r.status_code == 403, r.text


# ---------------------------------------------------------------------------- admin console


def test_admin_user_actions_and_self_protection(owner_db):
    a_email, a_secret = make_admin(owner_db)
    admin = login(a_email, secret=a_secret)
    me = admin.get("/api/auth/me").json()["user"]["id"]
    for action in ("suspend", "revoke-admin", "reject", "reset-mfa"):
        assert admin.post(f"/api/admin/users/{me}/{action}").status_code == 400
    email, uid, _ = make_user(owner_db, "victim")
    assert admin.post(f"/api/admin/users/{uuid.uuid4()}/suspend").status_code == 404
    assert admin.post(f"/api/admin/users/{uid}/frobnicate").status_code in (404, 422)
    # quotas
    for bad in (
        {"max_workspaces": -1},
        {"daily_tokens": 1.5},
        {"max_workspaces": "lots"},
        {"max_storage_gb": 1e300},
    ):
        assert admin.put(f"/api/admin/users/{uid}/quotas", json=bad).status_code == 422, bad
    r = admin.put(f"/api/admin/users/{uid}/quotas", json={"max_workspaces": 0, "daily_tokens": 10**12})
    assert r.status_code == 200
    c = login(email)
    assert c.post("/api/workspaces", json={"name": "x"}).status_code == 403
    # an invited account's name is checked like any other
    r = admin.post(
        "/api/admin/users", json={"email": f"e2e-inv-{uuid.uuid4().hex[:6]}@{DOMAIN}", "name": "n" * 300}
    )
    assert r.status_code == 422, r.text
    # bad list parameters are a 422, not a database error
    for path in ("/api/admin/users", "/api/admin/outbox", "/api/admin/runs", "/api/admin/audit"):
        assert admin.get(path, params={"limit": -1}).status_code == 422, path
    # audit entries without secrets
    log = admin.get("/api/admin/audit", params={"action": "admin.user_quotas", "limit": 5}).json()
    assert log and log[0]["target_id"] == str(uid)


def test_reject_ends_sessions(owner_db):
    admin = admin_login(owner_db)
    email, uid, _ = make_user(owner_db, "rejectme")
    c = login(email)
    assert admin.post(f"/api/admin/users/{uid}/reject").status_code == 200
    assert c.get("/api/auth/me").status_code == 401
    with owner_db.begin() as db:
        n = db.execute(text("select count(*) from sessions where user_id = :u"), {"u": uid}).scalar_one()
    assert n == 0


# ---------------------------------------------------------------------------- outbox


def test_newline_in_names_never_reaches_email_headers(owner_db):
    o_email, _, _ = make_user(owner_db, "hdr")
    owner = login(o_email)
    r = owner.post("/api/workspaces", json={"name": "Team\r\nBcc: e2e-evil@example.com"})
    if r.status_code == 201:
        ws = r.json()["id"]
        target = f"e2e-new-{uuid.uuid4().hex[:6]}@{DOMAIN}"
        assert owner.post(f"/api/workspaces/{ws}/invitations", json={"email": target}).status_code == 201
        with owner_db.begin() as db:
            subject = db.execute(
                text("select subject from email_outbox where to_address = :e"), {"e": target}
            ).scalar_one()
        assert "\n" not in subject and "\r" not in subject, repr(subject)
    else:
        assert r.status_code == 422


def test_long_names_in_invitation_emails_do_not_break_the_invitation(owner_db):
    email, uid, _ = make_user(owner_db, "longname")
    with owner_db.begin() as db:
        db.execute(text("update users set name = :n where id = :i"), {"n": "N" * 200, "i": uid})
    c = login(email)
    ws = c.post("/api/workspaces", json={"name": "W" * 200}).json()["id"]
    r = c.post(
        f"/api/workspaces/{ws}/invitations", json={"email": f"e2e-long-{uuid.uuid4().hex[:6]}@{DOMAIN}"}
    )
    assert r.status_code == 201, r.text
