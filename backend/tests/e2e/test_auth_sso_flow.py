# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single sign-on account resolution against the real database (row-level security) and Valkey.

The API runs in-process (httpx ASGITransport); only the HTTP exchange with the identity provider is
replaced (`oidc.endpoints` / `oidc.complete`, which tests/unit/test_auth_oidc.py covers against a fake
IdP). Everything else is real: flow state in Valkey, the browser-binding cookie, linking rules, sign-up
mode, account status, MFA and the connected-accounts API.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_auth_sso_flow.py
"""

from __future__ import annotations

import uuid

import httpx
import pyotp
import pytest
from sqlalchemy import text

from tests.e2e.test_m1_flow import DOMAIN, PW, owner_db, reset_rate_limits  # noqa: F401  (fixtures)
from virelo import db as virelo_db
from virelo.api import deps
from virelo.api.app import create_app
from virelo.api.routers import sso
from virelo.config import get_settings
from virelo.security import crypto, oidc
from virelo.security.passwords import hash_password


class World:
    def __init__(self, owner, monkeypatch) -> None:
        self.owner = owner
        self.user: oidc.ExternalUser | None = None
        self.mode = "approval"
        self.seen: list[dict] = []
        self.slug = f"e2e-sso-{uuid.uuid4().hex[:8]}"
        self.provider_id = uuid.uuid4()

        async def endpoints(cfg, http):
            return oidc.Endpoints(
                authorization_endpoint="https://idp.example.com/auth",
                token_endpoint="https://idp.example.com/token",
            )

        async def complete(cfg, http, *, code, redirect_uri, code_verifier, nonce):
            self.seen.append(
                {"code": code, "redirect_uri": redirect_uri, "verifier": code_verifier, "nonce": nonce}
            )
            assert self.user is not None
            return self.user

        async def mode(s):
            return self.mode

        async def no_email(ids):
            return None

        monkeypatch.setattr(oidc, "endpoints", endpoints)
        monkeypatch.setattr(oidc, "complete", complete)
        monkeypatch.setattr(sso, "signup_mode", mode)
        monkeypatch.setattr(sso, "notify_after_commit", no_email)
        with owner.begin() as c:
            c.execute(
                text("""insert into identity_providers (id, slug, kind, display_name, enabled, client_id,
                        client_secret_enc, allowed_domains, created_at, updated_at)
                        values (:i, :s, 'oidc', 'E2E IdP', true, 'cid', :sec, cast(:d as jsonb), now(), now())"""),
                {
                    "i": self.provider_id,
                    "s": self.slug,
                    "sec": crypto.encrypt("csecret", sso.provider_secret_purpose(self.provider_id)),
                    "d": f'["{DOMAIN}"]',
                },
            )
            c.execute(text("update identity_providers set issuer = 'https://idp.example.com' where id = :i"),
                      {"i": self.provider_id})  # fmt: skip

    def client(self) -> httpx.AsyncClient:
        base = get_settings().public_url.rstrip("/")
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app()), base_url=base, headers={"Origin": base}
        )

    async def sso(
        self, c: httpx.AsyncClient, user: oidc.ExternalUser | None, *, next_path: str = "/w"
    ) -> dict:
        """Run start → callback; return the query of the final redirect (plus its path as `_path`)."""
        r = await c.get(f"/api/auth/sso/{self.slug}/start", params={"next": next_path})
        assert r.status_code == 303, r.text
        q = dict(httpx.URL(r.headers["location"]).params)
        assert q["code_challenge_method"] == "S256"
        self.user = user
        r = await c.get(
            f"/api/auth/sso/{self.slug}/callback", params={"code": "the-code", "state": q["state"]}
        )
        assert r.status_code == 303, r.text
        loc = httpx.URL(r.headers["location"])
        # the flow's verifier and nonce reached the token exchange
        assert self.seen[-1]["code"] == "the-code" and self.seen[-1]["nonce"] == q["nonce"]
        return dict(loc.params) | {"_path": loc.path}

    def row(self, sql: str, **kw):
        with self.owner.begin() as c:
            return c.execute(text(sql), kw).first()

    def cleanup(self) -> None:
        with self.owner.begin() as c:
            c.execute(text("delete from identity_providers where id = :i"), {"i": self.provider_id})


@pytest.fixture
async def world(owner_db, monkeypatch):  # noqa: F811
    # Engines and clients are cached per process; this test runs its own event loop.
    for f in (virelo_db.engine, virelo_db._sessionmaker, deps.valkey):
        f.cache_clear()
    w = World(owner_db, monkeypatch)
    yield w
    w.cleanup()
    await virelo_db.engine().dispose()
    await deps.valkey().aclose()
    for f in (virelo_db.engine, virelo_db._sessionmaker, deps.valkey):
        f.cache_clear()


def ext(email: str, *, sub: str | None = None, verified: bool = True) -> oidc.ExternalUser:
    return oidc.ExternalUser(
        subject=sub or uuid.uuid4().hex, email=email, email_verified=verified, name="E2E SSO"
    )


def addr(tag: str) -> str:
    return f"e2e-sso{tag}-{uuid.uuid4().hex[:8]}@{DOMAIN}"


async def test_sso_account_resolution(world: World):
    # --- new user, approval mode: account created, waits for approval; nothing for unverified or foreign
    email = addr("new")
    sub = uuid.uuid4().hex
    async with world.client() as c:
        q = await world.sso(c, ext(email, sub=sub))
        assert q["sso_error"] == "pending_approval" and q["next"] == "/w"
        assert "virelo_session" not in c.cookies
    row = world.row("select status, password_hash, email_verified_at from users where email = :e", e=email)
    assert (
        row.status == "pending_approval" and row.password_hash is None and row.email_verified_at is not None
    )
    assert world.row(
        "select count(*) n from user_identities i join users u on u.id = i.user_id where u.email = :e and i.subject = :s",
        e=email, s=sub,
    ).n == 1  # fmt: skip

    async with world.client() as c:
        # With a domain allow-list, an address the provider didn't verify can't match it.
        assert (await world.sso(c, ext(addr("unv"), verified=False)))["sso_error"] == "domain_not_allowed"
        world.row(
            "update identity_providers set allowed_domains = '[]' where id = :i returning id",
            i=world.provider_id,
        )
        assert (await world.sso(c, ext(addr("unv"), verified=False)))["sso_error"] == "idp_email_unverified"
        world.row(
            "update identity_providers set allowed_domains = cast(:d as jsonb) where id = :i returning id",
            i=world.provider_id, d=f'["{DOMAIN}"]',
        )  # fmt: skip
        assert (await world.sso(c, ext(f"e2e-x-{uuid.uuid4().hex[:6]}@other.example")))[
            "sso_error"
        ] == "domain_not_allowed"
        world.mode = "invite"
        invited = addr("inv")
        assert (await world.sso(c, ext(invited)))["sso_error"] == "invite_only"
        assert world.row("select id from users where email = :e", e=invited) is None
        world.mode = "approval"

    # --- approved: the same identity signs in; personal workspace created; SSO-only can't unlink
    world.row("update users set status = 'active' where email = :e returning id", e=email)
    async with world.client() as c:
        q = await world.sso(c, ext(email, sub=sub), next_path="/settings")
        assert q["_path"] == "/login" and "sso_error" not in q and q["next"] == "/settings"
        me = (await c.get("/api/auth/me")).json()
        assert me["user"]["email"] == email and me["mfa_verified"] is True and len(me["workspaces"]) == 1
        idents = (await c.get("/api/auth/identities")).json()
        assert len(idents) == 1 and idents[0]["provider"]["slug"] == world.slug
        r = await c.delete(f"/api/auth/identities/{idents[0]['id']}")
        assert r.status_code == 400  # the only way to sign in

    # --- existing verified password account: linked on a verified email, then signed in
    pw_email = addr("pw")
    uid = uuid.uuid4()
    world.row(
        """insert into users (id, email, name, password_hash, status, is_superadmin, totp_enabled, quotas,
           signup_note, email_verified_at) values (:i, :e, 'PW', :p, 'active', false, false, '{}', '', now())
           returning id""",
        i=uid, e=pw_email, p=hash_password(PW),
    )  # fmt: skip
    async with world.client() as c:
        q = await world.sso(c, ext(pw_email.upper()))
        assert "sso_error" not in q, q
        assert (await c.get("/api/auth/me")).json()["user"]["id"] == str(uid)
        # a second, different subject at the same provider claiming the same address is refused
        async with world.client() as c2:
            assert (await world.sso(c2, ext(pw_email)))["sso_error"] == "email_conflict"

    # --- pre-registered but unconfirmed account: the provider proves the address, the squatter loses it
    squat = addr("squat")
    world.row(
        """insert into users (id, email, name, password_hash, status, is_superadmin, totp_enabled, quotas,
           signup_note) values (:i, :e, 'Squatter', :p, 'pending_verification', false, false, '{}', '') returning id""",
        i=uuid.uuid4(), e=squat, p=hash_password(PW),
    )  # fmt: skip
    world.mode = "open"
    async with world.client() as c:
        q = await world.sso(c, ext(squat))
        assert "sso_error" not in q, q
        assert (await c.get("/api/auth/me")).json()["user"]["status"] == "active"
    row = world.row("select password_hash, email_verified_at from users where email = :e", e=squat)
    assert row.password_hash is None and row.email_verified_at is not None
    async with world.client() as c:
        assert (await c.post("/api/auth/login", json={"email": squat, "password": PW})).status_code == 401
    world.mode = "approval"

    # --- MFA still applies after SSO; suspended accounts are refused
    mfa_email = addr("mfa")
    mfa_sub = uuid.uuid4().hex
    secret = pyotp.random_base32()
    mid = uuid.uuid4()
    world.row(
        """insert into users (id, email, name, password_hash, status, is_superadmin, totp_enabled, totp_secret_enc,
           quotas, signup_note, email_verified_at) values (:i, :e, 'MFA', null, 'active', false, true, :t, '{}', '', now())
           returning id""",
        i=mid, e=mfa_email, t=crypto.encrypt(secret, f"totp:{mid}"),
    )  # fmt: skip
    async with world.client() as c:
        assert "sso_error" not in await world.sso(c, ext(mfa_email, sub=mfa_sub))
        r = await c.get("/api/workspaces")
        assert r.status_code == 401 and r.json()["detail"]["code"] == "mfa_required"
        assert (
            await c.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()})
        ).status_code == 200
        assert (await c.get("/api/workspaces")).status_code == 200
    world.row("update users set status = 'suspended' where id = :i returning id", i=mid)
    async with world.client() as c:
        assert (await world.sso(c, ext(mfa_email, sub=mfa_sub)))["sso_error"] == "suspended"
        assert "virelo_session" not in c.cookies


async def test_link_and_isolation(world: World):
    a_email, b_email = addr("la"), addr("lb")
    for e in (a_email, b_email):
        world.row(
            """insert into users (id, email, name, password_hash, status, is_superadmin, totp_enabled, quotas,
               signup_note, email_verified_at) values (:i, :e, 'L', :p, 'active', false, false, '{}', '', now())
               returning id""",
            i=uuid.uuid4(), e=e, p=hash_password(PW),
        )  # fmt: skip
    taken_sub = uuid.uuid4().hex
    async with world.client() as alice, world.client() as bob:
        for c, e in ((alice, a_email), (bob, b_email)):
            assert (await c.post("/api/auth/login", json={"email": e, "password": PW})).status_code == 200

        async def link(c: httpx.AsyncClient, user: oidc.ExternalUser) -> httpx.URL:
            r = await c.post("/api/auth/identities/link", json={"provider": world.slug})
            assert r.status_code == 200, r.text
            state = dict(httpx.URL(r.json()["url"]).params)["state"]
            world.user = user
            r = await c.get(f"/api/auth/sso/{world.slug}/callback", params={"code": "c", "state": state})
            assert r.status_code == 303
            return httpx.URL(r.headers["location"])

        # Linking does not need the same email address (the user is signed in and asked for it).
        loc = await link(alice, ext(f"alice.other@{DOMAIN}", sub=taken_sub))
        assert loc.path == "/settings" and dict(loc.params) == {"linked": world.slug}
        a_ident = (await alice.get("/api/auth/identities")).json()
        assert len(a_ident) == 1 and a_ident[0]["email"] == f"alice.other@{DOMAIN}"

        # Bob can't link an identity that belongs to Alice, can't see or remove hers.
        loc = await link(bob, ext(b_email, sub=taken_sub))
        assert dict(loc.params) == {"link_error": "already_linked"}
        assert (await bob.get("/api/auth/identities")).json() == []
        assert (await bob.delete(f"/api/auth/identities/{a_ident[0]['id']}")).status_code == 404

        # A link flow started by Alice can't be finished in Bob's browser session.
        r = await alice.post("/api/auth/identities/link", json={"provider": world.slug})
        state = dict(httpx.URL(r.json()["url"]).params)["state"]
        bob.cookies.set("virelo_sso", alice.cookies.get("virelo_sso"), path="/api/auth/sso")
        world.user = ext(b_email)
        r = await bob.get(f"/api/auth/sso/{world.slug}/callback", params={"code": "c", "state": state})
        assert dict(httpx.URL(r.headers["location"]).params) == {"link_error": "not_signed_in"}
        assert (await bob.get("/api/auth/identities")).json() == []

        # Signing in through the linked identity reaches Alice's account; her workspace stays hers.
        async with world.client() as c:
            assert "sso_error" not in await world.sso(c, ext(f"alice.other@{DOMAIN}", sub=taken_sub))
            me = (await c.get("/api/auth/me")).json()
            assert me["user"]["email"] == a_email
            ws = me["workspaces"][0]["id"]
        assert (await bob.get(f"/api/workspaces/{ws}")).status_code == 404

        assert (await alice.delete(f"/api/auth/identities/{a_ident[0]['id']}")).status_code == 204
        assert (await alice.get("/api/auth/identities")).json() == []
