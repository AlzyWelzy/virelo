# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of identity features against a running stack, through the Traefik entrypoint:
identity-provider administration, SSO start/callback guards, passkeys (registration, passwordless
sign-in, passkey as second factor, passkey-only administrators) and cross-user / cross-workspace
isolation of the new data.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_auth.py

`VIRELO_E2E_BASE_URL` points the test at another API base URL (default http://traefik:8000).
Throwaway accounts are @example.com and are removed afterwards (owner_db fixture); providers created
here are deleted at the end.
"""

from __future__ import annotations

import os
import uuid

import httpx
import pyotp
from sqlalchemy import create_engine, text

import tests.e2e.test_m1_flow as m1
from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.unit.softauthn import SoftAuthenticator
from virelo.api.routers.sso import bind_cookie
from virelo.config import get_settings
from virelo.security import passkeys as wa
from virelo.security.passwords import hash_password
from virelo.security.tokens import new_api_key

if os.environ.get("VIRELO_E2E_BASE_URL"):
    m1.BASE = os.environ["VIRELO_E2E_BASE_URL"]


def admin_client(db) -> httpx.Client:
    email, secret = make_admin(db)
    admin = client()
    assert admin.post("/api/auth/login", json={"email": email, "password": PW}).json() == {
        "mfa_required": True
    }
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def rp() -> wa.RelyingParty:
    return wa.relying_party(get_settings().public_url)


def register_passkey(c: httpx.Client, name: str = "Laptop") -> tuple[SoftAuthenticator, dict]:
    r = c.post("/api/auth/passkeys/register/options")
    assert r.status_code == 200, r.text
    a = SoftAuthenticator(rp_id=rp().id, origin=rp().origin)
    r = c.post(
        "/api/auth/passkeys/register/verify", json={"credential": a.create(r.json()["options"]), "name": name}
    )
    assert r.status_code == 201, r.text
    return a, r.json()


def passkey_login(a: SoftAuthenticator) -> tuple[httpx.Response, httpx.Client]:
    c = client()
    opts = c.post("/api/auth/passkeys/login/options").json()
    r = c.post(
        "/api/auth/passkeys/login/verify",
        json={"flow_id": opts["flow_id"], "credential": a.get(opts["options"])},
    )
    return r, c


def passkey_mfa(c: httpx.Client, a: SoftAuthenticator) -> httpx.Response:
    r = c.post("/api/auth/passkeys/mfa/options")
    assert r.status_code == 200, r.text
    return c.post("/api/auth/passkeys/mfa/verify", json={"credential": a.get(r.json()["options"])})


def test_identity_providers(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    anon = client()

    # Only superadmins manage providers.
    assert alice.get("/api/admin/identity-providers").status_code == 403
    assert alice.post("/api/admin/identity-providers", json={"kind": "github"}).status_code == 403

    slug = f"e2e-g-{uuid.uuid4().hex[:8]}"
    secret = f"e2e-secret-{uuid.uuid4().hex}"
    r = admin.post(
        "/api/admin/identity-providers",
        json={
            "kind": "google",
            "slug": slug,
            "client_id": "e2e.apps.googleusercontent.com",
            "client_secret": secret,
        },
    )
    assert r.status_code == 201, r.text
    prov = r.json()
    assert prov["enabled"] is False and prov["client_secret_set"] is True  # off by default
    # Google verifies addresses itself: matching existing accounts by email is on by default.
    assert prov["match_by_email"] is True and prov["trust_email"] is False
    assert secret not in r.text and "client_secret" not in prov
    assert prov["redirect_uri"].endswith(f"/api/auth/sso/{slug}/callback")
    try:
        assert slug not in {p["slug"] for p in anon.get("/api/auth/sso/providers").json()}

        # Validation: OIDC needs an https issuer; enabling needs credentials.
        r = admin.post("/api/admin/identity-providers", json={"kind": "oidc", "slug": f"{slug}-o"})
        assert r.status_code == 400
        r = admin.post(
            "/api/admin/identity-providers",
            json={"kind": "oidc", "slug": f"{slug}-o", "issuer": "http://idp.example.com"},
        )
        assert r.status_code == 400
        r = admin.post(
            "/api/admin/identity-providers", json={"kind": "github", "slug": f"{slug}-h", "enabled": True}
        )
        assert r.status_code == 400

        # nOAuth: addresses from a multi-tenant Microsoft app (or Google / GitHub) can't be "trusted".
        for body in (
            {"kind": "microsoft", "tenant": "organizations", "trust_email": True},
            {"kind": "microsoft", "tenant": "common", "trust_email": True},
            {"kind": "microsoft", "tenant": "", "trust_email": True},
            {"kind": "google", "trust_email": True},
        ):
            r = admin.post("/api/admin/identity-providers", json={**body, "slug": f"{slug}-m"})
            assert r.status_code == 400, (body, r.text)
        r = admin.post(
            "/api/admin/identity-providers",
            json={
                "kind": "microsoft",
                "slug": f"{slug}-m",
                "tenant": "contoso.onmicrosoft.com",
                "trust_email": True,
            },
        )
        assert r.status_code == 201, r.text
        ms = r.json()
        try:
            assert ms["trust_email"] is True and ms["match_by_email"] is False  # off by default for Microsoft
            r = admin.patch(f"/api/admin/identity-providers/{ms['id']}", json={"tenant": "common"})
            assert r.status_code == 400  # trust would now cover every tenant
            r = admin.patch(
                f"/api/admin/identity-providers/{ms['id']}", json={"tenant": "common", "trust_email": False}
            )
            assert r.status_code == 200 and r.json()["tenant"] == "common"
        finally:
            admin.delete(f"/api/admin/identity-providers/{ms['id']}")

        r = admin.patch(
            f"/api/admin/identity-providers/{prov['id']}",
            json={"enabled": True, "allowed_domains": ["Example.com"]},
        )
        assert r.status_code == 200 and r.json()["enabled"] and r.json()["allowed_domains"] == ["example.com"]
        public = anon.get("/api/auth/sso/providers").json()
        assert {"slug": slug, "display_name": "Google", "kind": "google"} in public

        # Secret encrypted at rest; changes audited without it.
        with owner_db.begin() as c:
            blob = c.execute(
                text("select client_secret_enc from identity_providers where slug = :s"), {"s": slug}
            ).scalar_one()
            audits = c.execute(
                text("select action, details::text from audit_log where target_id = :i order by id"),
                {"i": prov["id"]},
            ).all()
        assert bytes(blob)[:2] == b"v1" and secret.encode() not in bytes(blob)
        assert [a for a, _ in audits] == ["admin.idp_create", "admin.idp_update"]
        assert all(secret not in d for _, d in audits)

        # Start: redirect to Google with PKCE, state and nonce; a browser-binding cookie is set.
        r = anon.get(f"/api/auth/sso/{slug}/start", params={"next": "/settings"}, follow_redirects=False)
        assert r.status_code == 303, r.text
        loc = httpx.URL(r.headers["location"])
        assert loc.host == "accounts.google.com", loc
        q = dict(loc.params)
        assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
        assert q["state"] and q["nonce"] and q["client_id"] == "e2e.apps.googleusercontent.com"
        bind = r.cookies[bind_cookie(q["state"])]  # one binding cookie per flow

        def callback(params: dict, cookie: str | None) -> httpx.URL:
            with httpx.Client(base_url=m1.BASE, timeout=60) as c:
                headers = {"Cookie": f"{bind_cookie(params['state'])}={cookie}"} if cookie else {}
                resp = c.get(f"/api/auth/sso/{slug}/callback", params=params, headers=headers)
            assert resp.status_code == 303, resp.text
            return httpx.URL(resp.headers["location"])

        # A callback URL replayed in another browser (no or a wrong binding cookie) is refused, and does
        # not use the flow up: the browser that started it can still finish it (here the bogus code then
        # fails at Google's token endpoint, generically).
        assert dict(callback({"code": "x", "state": q["state"]}, None).params)["sso_error"] == "expired"
        assert dict(callback({"code": "x", "state": q["state"]}, "forged").params)["sso_error"] == "expired"
        assert (
            dict(callback({"code": "bogus", "state": q["state"]}, bind).params)["sso_error"] == "sso_failed"
        )
        # ...once: the state is single-use.
        assert dict(callback({"code": "bogus", "state": q["state"]}, bind).params)["sso_error"] == "expired"

        # Linking from Settings returns the provider URL for the signed-in user.
        r = alice.post("/api/auth/identities/link", json={"provider": slug})
        assert r.status_code == 200 and httpx.URL(r.json()["url"]).host == "accounts.google.com"
        assert alice.post("/api/auth/identities/link", json={"provider": "no-such"}).status_code == 404
        assert alice.get("/api/auth/identities").json() == []
    finally:
        assert admin.delete(f"/api/admin/identity-providers/{prov['id']}").status_code == 204
    assert slug not in {p["slug"] for p in anon.get("/api/auth/sso/providers").json()}
    assert (
        anon.get(f"/api/auth/sso/{slug}/start", follow_redirects=False)
        .headers["location"]
        .endswith("sso_error=provider_unavailable")
    )


def test_passkeys_and_isolation(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    a_email, alice = signup_and_activate(owner_db, admin, "alice")
    b_email, bob = signup_and_activate(owner_db, admin, "bob")
    alice_ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]

    # --- register
    key, pk = register_passkey(alice)
    assert pk["name"] == "Laptop" and pk["backed_up"] is True
    assert [p["id"] for p in alice.get("/api/auth/passkeys").json()] == [pk["id"]]
    assert alice.get("/api/auth/me").json()["mfa_methods"] == ["passkey"]
    # the same registration answer can't be replayed (challenge is single-use)
    other = SoftAuthenticator(rp_id=rp().id, origin=rp().origin)
    r = alice.post(
        "/api/auth/passkeys/register/verify",
        json={"credential": other.create({"challenge": "AAAA", "user": {"id": "AAAA"}})},
    )
    assert r.status_code == 400
    assert (
        alice.patch(f"/api/auth/passkeys/{pk['id']}", json={"name": "Work laptop"}).json()["name"]
        == "Work laptop"
    )

    # --- isolation: bob can't see or touch alice's passkey, at the API or the database layer
    assert bob.get("/api/auth/passkeys").json() == []
    assert bob.patch(f"/api/auth/passkeys/{pk['id']}", json={"name": "pwned"}).status_code == 404
    assert bob.delete(f"/api/auth/passkeys/{pk['id']}").status_code == 404
    assert bob.get(f"/api/workspaces/{alice_ws}").status_code == 404
    with owner_db.begin() as c:
        alice_id = c.execute(text("select id from users where email = :e"), {"e": a_email}).scalar_one()
        bob_id = c.execute(text("select id from users where email = :e"), {"e": b_email}).scalar_one()
    app_db = create_engine(get_settings().database_url)
    try:
        with app_db.begin() as c:
            c.execute(text("select set_config('virelo.user_id', :u, true)"), {"u": str(bob_id)})
            assert (
                c.execute(
                    text("select count(*) from passkeys where user_id = :a"), {"a": alice_id}
                ).scalar_one()
                == 0
            )
            assert (
                c.execute(text("update passkeys set name = 'x' where user_id = :a"), {"a": alice_id}).rowcount
                == 0
            )
            c.execute(text("select set_config('virelo.user_id', :u, true)"), {"u": str(alice_id)})
            assert c.execute(text("select count(*) from passkeys")).scalar_one() == 1
    finally:
        app_db.dispose()

    # --- passwordless sign-in
    r, pc = passkey_login(key)
    assert r.status_code == 200 and r.json() == {"mfa_required": False}, r.text
    me = pc.get("/api/auth/me").json()
    assert me["user"]["email"] == a_email and me["mfa_verified"] is True
    assert pc.get(f"/api/workspaces/{alice_ws}").status_code == 200
    # a cloned authenticator (counter did not advance) is refused
    clone = SoftAuthenticator(rp_id=key.rp_id, origin=key.origin, key=key.key, credential_id=key.credential_id,
                              sign_count=0, user_handle=key.user_handle)  # fmt: skip
    r, _ = passkey_login(clone)
    assert r.status_code == 400
    # a challenge can't be used twice
    c = client()
    opts = c.post("/api/auth/passkeys/login/options").json()
    cred = key.get(opts["options"])
    assert (
        c.post(
            "/api/auth/passkeys/login/verify", json={"flow_id": opts["flow_id"], "credential": cred}
        ).status_code
        == 200
    )
    assert (
        c.post(
            "/api/auth/passkeys/login/verify", json={"flow_id": opts["flow_id"], "credential": cred}
        ).status_code
        == 400
    )

    # --- with a passkey, a password alone is no longer enough
    c = client()
    assert c.post("/api/auth/login", json={"email": a_email, "password": PW}).json() == {"mfa_required": True}
    r = c.get("/api/workspaces")
    assert r.status_code == 401 and r.json()["detail"]["code"] == "mfa_required"
    r = c.post("/api/auth/login/mfa", json={"code": "123456"})  # no TOTP: must not wave the session through
    assert r.status_code == 400 and r.json()["detail"]["code"] == "use_passkey"
    assert c.get("/api/workspaces").status_code == 401
    assert passkey_mfa(c, key).status_code == 200
    assert c.get("/api/workspaces").status_code == 200

    # --- connected accounts: isolation of identities (row planted directly; no IdP in this test)
    prov = admin.post(
        "/api/admin/identity-providers",
        json={
            "kind": "github",
            "slug": f"e2e-h-{uuid.uuid4().hex[:8]}",
            "client_id": "x",
            "client_secret": "y",
        },
    ).json()
    try:
        ident_id = uuid.uuid4()
        with owner_db.begin() as c2:
            c2.execute(
                text(
                    "insert into user_identities (id, user_id, provider_id, subject, email) values (:i, :u, :p, 's-1', :e)"
                ),
                {"i": ident_id, "u": alice_id, "p": prov["id"], "e": a_email},
            )
        assert [i["id"] for i in alice.get("/api/auth/identities").json()] == [str(ident_id)]
        assert bob.get("/api/auth/identities").json() == []
        assert bob.delete(f"/api/auth/identities/{ident_id}").status_code == 404
        assert (
            alice.delete(f"/api/auth/identities/{ident_id}").status_code == 204
        )  # alice still has a password
        assert alice.get("/api/auth/identities").json() == []
    finally:
        admin.delete(f"/api/admin/identity-providers/{prov['id']}")

    # --- delete the passkey: password sign-in no longer asks for a second factor
    assert alice.delete(f"/api/auth/passkeys/{pk['id']}").status_code == 204
    assert alice.get("/api/auth/passkeys").json() == []
    c = client()
    assert c.post("/api/auth/login", json={"email": a_email, "password": PW}).json() == {
        "mfa_required": False
    }


def test_passkey_satisfies_admin_mfa(owner_db):  # noqa: F811  (fixture imported above)
    """A superadmin with a passkey and no authenticator app gets into the admin APIs and /admin."""
    email = f"e2e-pkadmin-{uuid.uuid4().hex[:8]}@{m1.DOMAIN}"
    with owner_db.begin() as c:
        c.execute(
            text("""insert into users (id, email, name, password_hash, status, is_superadmin, totp_enabled,
                    quotas, signup_note, email_verified_at)
                    values (:id, :e, 'E2E passkey admin', :pw, 'active', true, false, '{}', '', now())"""),
            {"id": uuid.uuid4(), "e": email, "pw": hash_password(PW)},
        )
    adm = client()
    assert adm.post("/api/auth/login", json={"email": email, "password": PW}).json() == {
        "mfa_required": False
    }
    r = adm.get("/api/admin/overview")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_setup_required"
    assert adm.get("/api/internal/forward-auth/superadmin").status_code == 401

    # Without a second factor an administrator can't mint API keys, and a key they already hold doesn't
    # reach the admin APIs either.
    r = adm.post("/api/auth/api-keys", json={"name": "admin key"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_setup_required"
    api_key, prefix, digest = new_api_key()
    with owner_db.begin() as c:
        c.execute(
            text("""insert into api_keys (id, user_id, name, prefix, key_hash, scopes)
                    select :k, id, 'old key', :p, :h, '[]' from users where email = :e"""),
            {"k": uuid.uuid4(), "p": prefix, "h": digest, "e": email},
        )
    bearer = {"Authorization": f"Bearer {api_key}"}
    with httpx.Client(base_url=m1.BASE, timeout=60) as raw:
        r = raw.get("/api/admin/overview", headers=bearer)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_setup_required"

    # A second session opened with the password alone, "verified" through the no-factor MFA endpoint...
    stale = client()
    assert stale.post("/api/auth/login", json={"email": email, "password": PW}).json() == {
        "mfa_required": False
    }
    assert stale.post("/api/auth/login/mfa", json={"code": "000000"}).status_code == 200

    key, pk = register_passkey(adm, "Security key")
    assert adm.get("/api/admin/overview").status_code == 200
    assert adm.get("/api/internal/forward-auth/superadmin").status_code == 200
    # ...is signed out when the first second factor is enrolled, so it can't reach /admin.
    assert stale.get("/api/auth/me").status_code == 401
    assert stale.get("/api/internal/forward-auth/superadmin").status_code == 401
    with httpx.Client(base_url=m1.BASE, timeout=60) as raw:
        assert raw.get("/api/admin/overview", headers=bearer).status_code == 200  # owner now has MFA
    r = adm.post("/api/auth/api-keys", json={"name": "admin key"})
    assert r.status_code == 201, r.text

    # New sign-in: password, then the passkey as second factor.
    c = client()
    assert c.post("/api/auth/login", json={"email": email, "password": PW}).json() == {"mfa_required": True}
    assert c.get("/api/admin/overview").status_code == 401
    assert c.get("/api/internal/forward-auth/superadmin").status_code == 401
    assert passkey_mfa(c, key).status_code == 200
    assert c.get("/api/admin/overview").status_code == 200

    # The last second factor of an administrator can't be removed.
    r = adm.delete(f"/api/auth/passkeys/{pk['id']}")
    assert r.status_code == 400
