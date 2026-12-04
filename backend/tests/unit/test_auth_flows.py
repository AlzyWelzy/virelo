# SPDX-License-Identifier: AGPL-3.0-or-later
"""SSO callback guards, one-time flow state, account-matching rules, MFA accounting and admin input
validation.

No database or Valkey: the state store is an in-memory fake, the callback is driven up to the point where
it would touch the database, and handlers that do touch it get a recording fake session.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request

from virelo.api import deps
from virelo.api.routers import admin_identity, auth, passkeys, sso
from virelo.db.models import Session, User, UserStatus
from virelo.db.models_auth import IdentityProvider, ProviderKind
from virelo.security import oidc
from virelo.security import passkeys as wa
from virelo.security.tokens import token_hash
from virelo.services import auth_state


class FakeStore:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int] = {}

    async def set(self, key: str, value: str, ex: int) -> None:
        self.data[key], self.ttl[key] = value, ex

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def getdel(self, key: str) -> str | None:
        return self.data.pop(key, None)


@pytest.fixture
def store(monkeypatch) -> FakeStore:
    s = FakeStore()
    monkeypatch.setattr(auth_state, "_store", lambda: s)
    return s


@pytest.fixture
def app(monkeypatch, store):
    async def no_limit(*a, **kw) -> None:
        return None

    monkeypatch.setattr(sso, "rate_limit", no_limit)
    monkeypatch.setenv("VIRELO_PUBLIC_URL", "https://virelo.example.org")
    from virelo.config import get_settings

    get_settings.cache_clear()
    from fastapi import FastAPI

    a = FastAPI()
    a.include_router(sso.router, prefix="/api")
    yield a
    get_settings.cache_clear()


# ---------------------------------------------------------------------------- flow state


async def test_state_is_single_use_and_expires(store):
    await auth_state.put("sso", "abc", {"x": 1}, 600)
    assert store.ttl["authflow:sso:abc"] == 600
    assert await auth_state.take("sso", "abc") == {"x": 1}
    assert await auth_state.take("sso", "abc") is None  # replay
    assert await auth_state.take("sso", "") is None
    assert await auth_state.take("sso", "x" * 500) is None
    store.data["authflow:sso:bad"] = "not json"
    assert await auth_state.take("sso", "bad") is None
    await auth_state.put("passkey-reg", "abc", {"y": 2}, 60)
    assert await auth_state.take("sso", "abc") is None  # kinds are separate namespaces
    assert await auth_state.peek("passkey-reg", "abc") == {"y": 2}
    assert await auth_state.peek("passkey-reg", "abc") == {"y": 2}  # peeking doesn't consume
    assert await auth_state.take("passkey-reg", "abc") == {"y": 2}
    assert await auth_state.peek("passkey-reg", "abc") is None


# ---------------------------------------------------------------------------- callback guards


def _flow(bind: str, **kw) -> dict:
    return {
        "provider_id": str(uuid.uuid4()),
        "slug": "acme",
        "nonce": "n",
        "verifier": "v",
        "mode": "login",
        "user_id": None,
        "next": "/w/123",
        "bind": token_hash(bind),
    } | kw


def _location(r) -> tuple[str, dict[str, list[str]]]:
    assert r.status_code == 303, r.text
    u = urlparse(r.headers["location"])
    return f"{u.scheme}://{u.netloc}{u.path}", parse_qs(u.query)


async def test_callback_without_known_state_is_expired(app):
    c = TestClient(app, follow_redirects=False)
    where, q = _location(c.get("/api/auth/sso/acme/callback", params={"code": "c", "state": "nope"}))
    assert where == "https://virelo.example.org/login" and q["sso_error"] == ["expired"]


def _bind(c: TestClient, state: str, value: str) -> None:
    c.cookies.set(sso.bind_cookie(state), value)


async def test_callback_needs_the_browser_that_started_the_flow(app, store):
    await auth_state.put("sso", "st1", _flow("bind-secret"), 600)
    c = TestClient(app, follow_redirects=False)
    # A victim's browser opening an attacker's callback URL has no (or another) binding cookie.
    _, q = _location(c.get("/api/auth/sso/acme/callback", params={"code": "c", "state": "st1"}))
    assert q["sso_error"] == ["expired"]
    _bind(c, "st1", "attackers-cookie")
    _, q = _location(c.get("/api/auth/sso/acme/callback", params={"code": "c", "state": "st1"}))
    assert q["sso_error"] == ["expired"]
    # ...and the cookie of another flow doesn't fit this one.
    _bind(c, "st-other", "bind-secret")
    _, q = _location(c.get("/api/auth/sso/acme/callback", params={"code": "c", "state": "st1"}))
    assert q["sso_error"] == ["expired"]
    # None of those attempts used the state up: whoever only has the URL can't burn the real flow.
    assert "authflow:sso:st1" in store.data


async def test_callback_with_the_binding_cookie_consumes_the_state_once(app, store):
    await auth_state.put("sso", "st1", _flow("bind-secret", slug="other"), 600)
    c = TestClient(app, follow_redirects=False)
    _bind(c, "st1", "bind-secret")
    # Slug mismatch stops the flow before any database work, after the state was taken.
    r = c.get("/api/auth/sso/acme/callback", params={"code": "c", "state": "st1"})
    _, q = _location(r)
    assert q["sso_error"] == ["expired"] and "authflow:sso:st1" not in store.data
    assert sso.bind_cookie("st1") in r.headers["set-cookie"]  # the flow's cookie is cleared


def test_each_flow_has_its_own_binding_cookie():
    a, b = sso.bind_cookie("state-a"), sso.bind_cookie("state-b")
    assert a != b and a.startswith("virelo_sso_") and "state-a" not in a
    assert a == sso.bind_cookie("state-a")


async def test_callback_rejects_slug_swap_and_reports_cancel(app, store):
    c = TestClient(app, follow_redirects=False)
    for st in ("st2", "st3", "st4", "st5"):
        _bind(c, st, "b")
    await auth_state.put("sso", "st2", _flow("b"), 600)
    _, q = _location(c.get("/api/auth/sso/other/callback", params={"code": "c", "state": "st2"}))
    assert q["sso_error"] == ["expired"] and q["next"] == ["/w/123"]
    await auth_state.put("sso", "st3", _flow("b"), 600)
    _, q = _location(c.get("/api/auth/sso/acme/callback", params={"error": "access_denied", "state": "st3"}))
    assert q["sso_error"] == ["cancelled"]
    await auth_state.put("sso", "st4", _flow("b", mode="link", user_id=str(uuid.uuid4())), 600)
    where, q = _location(
        c.get("/api/auth/sso/acme/callback", params={"error": "server_error", "state": "st4"})
    )
    assert where == "https://virelo.example.org/settings" and q["link_error"] == ["sso_failed"]
    await auth_state.put("sso", "st5", _flow("b"), 600)
    _, q = _location(c.get("/api/auth/sso/acme/callback", params={"state": "st5"}))  # no code
    assert q["sso_error"] == ["sso_failed"]


SAFE_NEXT_GOOD = ["/", "/w/1?x=2", "/settings#connected-accounts", "/admin", "/a/b:c", " /w/1 "]
SAFE_NEXT_BAD = [
    None,
    "",
    "https://evil.example",
    "//evil.example",
    "/\\evil.example",
    "\\/evil.example",
    "/a\\b",
    "javascript:alert(1)",
    "/\t/evil.example",  # browsers drop the tab: "//evil.example"
    "/\n/evil.example",
    "/\r/evil.example",
    "\t//evil.example",
    "/\x00/evil.example",
    "/\x7f/evil.example",
    "/" + "a" * 600,
]


@pytest.mark.parametrize("good", SAFE_NEXT_GOOD)
def test_safe_next_allows_local_paths(good):
    assert sso.safe_next(good) == good.strip()


@pytest.mark.parametrize("bad", SAFE_NEXT_BAD)
def test_safe_next_refuses_everything_else(bad):
    assert sso.safe_next(bad) == "/"
    assert sso.safe_next(bad, "/admin") == "/admin"


def test_usable_requires_credentials_and_issuer():
    def prov(**kw):
        base = dict(
            enabled=True,
            client_id="id",
            client_secret_enc=b"x",
            issuer="",
            kind=SimpleNamespace(value="google"),
        )
        return SimpleNamespace(**(base | kw))

    assert sso.is_usable(prov())
    assert not sso.is_usable(prov(enabled=False))
    assert not sso.is_usable(prov(client_id=""))
    assert not sso.is_usable(prov(client_secret_enc=None))
    assert not sso.is_usable(prov(kind=SimpleNamespace(value="oidc")))
    assert sso.is_usable(prov(kind=SimpleNamespace(value="oidc"), issuer="https://idp.example.com"))


# ---------------------------------------------------------------------------- MFA accounting


def _principal(*, totp: bool, passkey: bool, verified: bool, api_key: bool = False) -> deps.Principal:
    user = SimpleNamespace(totp_enabled=totp, is_superadmin=True)
    session = None if api_key else SimpleNamespace(mfa_verified=verified)
    return deps.Principal(user=user, session=session, via_api_key=api_key, has_passkey=passkey)  # type: ignore[arg-type]


def test_passkey_counts_as_enrolled_mfa():
    assert not _principal(totp=False, passkey=False, verified=False).mfa_enrolled
    assert _principal(totp=False, passkey=False, verified=False).mfa_ok  # nothing to verify
    assert _principal(totp=False, passkey=True, verified=False).mfa_enrolled
    assert not _principal(totp=False, passkey=True, verified=False).mfa_ok  # password alone is not enough
    assert _principal(totp=False, passkey=True, verified=True).mfa_ok
    assert not _principal(totp=True, passkey=False, verified=False).mfa_ok
    assert _principal(totp=False, passkey=False, verified=False, api_key=True).mfa_ok


async def test_superadmin_with_only_a_passkey_passes_the_admin_gate():
    assert await deps.superadmin(_principal(totp=False, passkey=True, verified=True))
    with pytest.raises(HTTPException) as e:
        await deps.superadmin(_principal(totp=False, passkey=False, verified=True))
    assert e.value.detail["code"] == "mfa_setup_required"


async def test_superadmin_api_key_needs_an_owner_with_mfa():
    with pytest.raises(HTTPException) as e:
        await deps.superadmin(_principal(totp=False, passkey=False, verified=False, api_key=True))
    assert e.value.status_code == 403 and e.value.detail["code"] == "mfa_setup_required"
    assert await deps.superadmin(_principal(totp=True, passkey=False, verified=False, api_key=True))
    assert await deps.superadmin(_principal(totp=False, passkey=True, verified=False, api_key=True))


# ---------------------------------------------------------------------------- recording fake database


class FakeDB:
    """Stands in for an AsyncSession: `get` serves the given objects by model, `scalar` answers from a
    queue, and every statement passed to `execute` is kept for inspection."""

    def __init__(self, objects: dict[type, Any] | None = None, scalars: list[Any] | None = None) -> None:
        self.objects = objects or {}
        self.scalars = list(scalars or [])
        self.executed: list[str] = []
        self.added: list[Any] = []
        self.flush_error: Exception | None = None

    async def get(self, model, key, **kw):
        return self.objects.get(model)

    async def scalar(self, stmt):
        return self.scalars.pop(0) if self.scalars else None

    async def execute(self, stmt, *a, **kw):
        self.executed.append(str(stmt.compile(compile_kwargs={"literal_binds": False})))
        return SimpleNamespace(rowcount=0)

    def add(self, obj) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        if self.flush_error:
            raise self.flush_error

    async def refresh(self, obj) -> None:
        obj.id = obj.id or uuid.uuid4()


def fake_db_session(db: FakeDB):
    @asynccontextmanager
    async def _session(*a, **kw):
        yield db

    return _session


async def _no_audit(*a, **kw) -> None:
    return None


def _request(method: str = "POST") -> Request:
    return Request({"type": "http", "method": method, "path": "/", "headers": [], "query_string": b""})


# ---------------------------------------------------------------------------- finding: MFA bypass (4, 5)


async def test_login_mfa_without_a_factor_does_not_mark_the_session_verified(monkeypatch):
    user = SimpleNamespace(id=uuid.uuid4(), totp_enabled=False, totp_secret_enc=None, is_superadmin=True)
    sess = SimpleNamespace(id="sid", mfa_verified=False)
    db = FakeDB({User: user, Session: sess})

    async def principal(request):
        return deps.Principal(user=user, session=sess, has_passkey=False)  # type: ignore[arg-type]

    async def no_limit(*a, **kw) -> None:
        return None

    monkeypatch.setattr(auth, "load_principal", principal)
    monkeypatch.setattr(auth, "rate_limit", no_limit)
    monkeypatch.setattr(auth, "db_session", fake_db_session(db))
    assert await auth.login_mfa(auth.CodeIn(code="000000"), _request()) == {"ok": True}
    # Before the fix this flag was set, and the session then stayed "MFA done" after a factor was enrolled.
    assert sess.mfa_verified is False


async def test_superadmin_without_mfa_cannot_create_api_keys():
    for p in (
        _principal(totp=False, passkey=False, verified=False),  # nothing enrolled
        _principal(totp=True, passkey=False, verified=False),  # enrolled, this session not verified
        _principal(totp=False, passkey=True, verified=False),
    ):
        with pytest.raises(HTTPException) as e:
            await auth.create_api_key(auth.ApiKeyIn(name="k"), _request(), p)
        assert e.value.status_code == 403


def _passkey_setup(monkeypatch, *, totp: bool, existing: int, flush_error: Exception | None = None):
    user = SimpleNamespace(id=uuid.uuid4(), totp_enabled=totp, is_superadmin=True)
    sess = SimpleNamespace(id="current", mfa_verified=False)
    db = FakeDB({User: user, Session: sess}, scalars=[None, existing])
    db.flush_error = flush_error

    async def session_principal(request, *, mfa_pending_ok):
        return deps.Principal(user=user, session=sess, has_passkey=existing > 0)  # type: ignore[arg-type]

    async def take(kind, key):
        return {"challenge": "AAAA"}

    cred = wa.NewCredential(
        credential_id=b"\x01" * 16,
        public_key=b"pk",
        sign_count=0,
        aaguid="",
        transports=[],
        backed_up=False,
    )
    monkeypatch.setattr(passkeys, "_session_principal", session_principal)
    monkeypatch.setattr(passkeys.auth_state, "take", take)
    monkeypatch.setattr(passkeys.wa, "relying_party", lambda: None)
    monkeypatch.setattr(passkeys.wa, "verify_registration", lambda rp, c, ch: cred)
    monkeypatch.setattr(passkeys, "db_session", fake_db_session(db))
    monkeypatch.setattr(passkeys, "audit", _no_audit)
    return db, sess


def _deletes_other_sessions(db: FakeDB) -> bool:
    return any(q.startswith("DELETE FROM sessions") and "sessions.id !=" in q for q in db.executed)


async def test_first_passkey_signs_out_every_other_session(monkeypatch):
    db, sess = _passkey_setup(monkeypatch, totp=False, existing=0)
    out = await passkeys.register_verify(passkeys.RegisterIn(credential={}, name="Key"), _request())
    assert out["name"] == "Key" and sess.mfa_verified is True
    assert _deletes_other_sessions(db)


@pytest.mark.parametrize(("totp", "existing"), [(True, 0), (False, 1)])
async def test_additional_factor_keeps_other_sessions(monkeypatch, totp, existing):
    # With a factor already enrolled, other sessions had to pass it; they stay.
    db, _ = _passkey_setup(monkeypatch, totp=totp, existing=existing)
    await passkeys.register_verify(passkeys.RegisterIn(credential={}, name="Key"), _request())
    assert not _deletes_other_sessions(db)


async def test_passkey_registered_elsewhere_is_a_409_not_a_500(monkeypatch):
    # Another account's identical credential is invisible under row-level security; the unique index
    # catches it at flush.
    err = IntegrityError("insert", {}, Exception("duplicate key value violates unique constraint"))
    db, sess = _passkey_setup(monkeypatch, totp=False, existing=0, flush_error=err)
    with pytest.raises(HTTPException) as e:
        await passkeys.register_verify(passkeys.RegisterIn(credential={}, name="Key"), _request())
    assert e.value.status_code == 409
    assert sess.mfa_verified is False and not _deletes_other_sessions(db)


# ---------------------------------------------------------------------------- finding: auto-linking (2, 3)


def _user(**kw) -> SimpleNamespace:
    base = dict(
        id=uuid.uuid4(),
        email="owner@example.org",
        name="Owner",
        is_superadmin=False,
        status=UserStatus.active,
        email_verified_at="2026-01-01",
        password_hash="h",
        totp_enabled=True,
        totp_secret_enc=b"t",
    )
    return SimpleNamespace(**(base | kw))


PROV = sso._Prov(id=uuid.uuid4(), slug="acme", display_name="Acme SSO")


def _pcfg(match: bool) -> oidc.ProviderConfig:
    return oidc.ProviderConfig(kind="oidc", client_id="c", client_secret="s", match_by_email=match)


async def test_auto_link_only_when_the_provider_is_set_to_match_by_email():
    assert await sso._auto_link_refusal(FakeDB(scalars=[0]), _user(), PROV, _pcfg(False)) == (
        "match_by_email_off"
    )
    assert await sso._auto_link_refusal(FakeDB(scalars=[0]), _user(), PROV, _pcfg(True)) is None


async def test_never_auto_link_into_an_administrator():
    admin = _user(is_superadmin=True)
    assert await sso._auto_link_refusal(FakeDB(scalars=[0]), admin, PROV, _pcfg(True)) == "administrator"


async def test_auto_link_refusals_for_conflicts_and_unconfirmed_accounts():
    assert await sso._auto_link_refusal(FakeDB(scalars=[1]), _user(), PROV, _pcfg(True)) == "conflict"
    # In use but its address never confirmed (e.g. approved by an admin): the owner links from Settings.
    unconfirmed = _user(email_verified_at=None, status=UserStatus.active)
    assert (
        await sso._auto_link_refusal(FakeDB(scalars=[0]), unconfirmed, PROV, _pcfg(True))
        == "account_email_unconfirmed"
    )
    # Still waiting for its own confirmation: the provider's verified address wins (squatter is evicted).
    squat = _user(email_verified_at=None, status=UserStatus.pending_verification)
    assert await sso._auto_link_refusal(FakeDB(scalars=[0]), squat, PROV, _pcfg(True)) is None


async def test_squatter_eviction_removes_every_way_back_in():
    db = FakeDB()
    squat = _user(email_verified_at=None, status=UserStatus.pending_verification)
    await sso._evict_squatter(db, squat, "now")  # type: ignore[arg-type]
    assert squat.password_hash is None and squat.totp_enabled is False and squat.totp_secret_enc is None
    done = "\n".join(db.executed)
    for stmt in (
        "DELETE FROM sessions",
        "DELETE FROM email_tokens",
        "UPDATE api_keys SET revoked_at",
        "DELETE FROM passkeys",
        "DELETE FROM user_identities",
    ):
        assert stmt in done, stmt


async def test_owner_is_emailed_when_a_provider_is_auto_linked(monkeypatch):
    sent: list[tuple[str, str, str]] = []

    async def send_email(s, to, subject, body):
        sent.append((to, subject, body))
        return "outbox-1"

    monkeypatch.setattr(sso, "send_email", send_email)
    ext = oidc.ExternalUser(subject="s", email="owner@example.org", email_verified=True)
    assert await sso._linked_notice(FakeDB(), _user(), PROV, ext) == "outbox-1"  # type: ignore[arg-type]
    (to, subject, body) = sent[0]
    assert to == "owner@example.org" and "Acme SSO" in subject
    assert "/settings#connected-accounts" in body and "wasn't" in body


# ---------------------------------------------------------------------------- admin input


def test_provider_fields_validation():
    f = admin_identity.ProviderFields(allowed_domains=[" Example.org ", "@corp.example", "", "example.org"])
    assert f.allowed_domains == ["example.org", "corp.example"]
    for bad in (["not a domain"], ["*.example.org"], ["example"]):
        with pytest.raises(ValidationError):
            admin_identity.ProviderFields(allowed_domains=bad)
    assert admin_identity.ProviderFields(scopes="  openid   email  groups ").scopes == "openid email groups"
    with pytest.raises(ValidationError):
        admin_identity.ProviderFields(scopes='openid "quoted"')
    assert admin_identity.ProviderFields(tenant="organizations").tenant == "organizations"
    with pytest.raises(ValidationError):
        admin_identity.ProviderFields(tenant="../../evil")
    with pytest.raises(ValidationError):
        admin_identity.ProviderCreate(kind="saml")


# ---------------------------------------------------------------------------- finding: nOAuth (1)


def _prov(kind: str, **kw) -> IdentityProvider:
    base = dict(
        id=uuid.uuid4(),
        slug=kind,
        kind=ProviderKind(kind),
        display_name=kind,
        enabled=False,
        client_id="",
        client_secret_enc=None,
        issuer="https://idp.example.com" if kind == "oidc" else "",
        tenant="",
        scopes="",
        allowed_domains=[],
        trust_email=False,
        match_by_email=oidc.DEFAULT_MATCH_BY_EMAIL[kind],
    )
    return IdentityProvider(**(base | kw))


@pytest.mark.parametrize("tenant", ["", "common", "organizations", "consumers", "Common"])
def test_admin_cannot_trust_emails_of_a_multi_tenant_microsoft_app(tenant):
    with pytest.raises(HTTPException) as e:
        admin_identity._apply(
            _prov("microsoft"), admin_identity.ProviderFields(tenant=tenant, trust_email=True), uuid.uuid4()
        )
    assert e.value.status_code == 400


def test_admin_trust_email_rules():
    actor = uuid.uuid4()
    p = _prov("microsoft")
    tid = "9f0c3a2e-1111-4a4a-8888-123456789abc"
    admin_identity._apply(p, admin_identity.ProviderFields(tenant=tid, trust_email=True), actor)
    assert p.trust_email and p.tenant == tid
    # Switching that provider to a multi-tenant endpoint while trust is on is refused too.
    with pytest.raises(HTTPException):
        admin_identity._apply(p, admin_identity.ProviderFields(tenant="organizations"), actor)
    admin_identity._apply(p, admin_identity.ProviderFields(tenant="organizations", trust_email=False), actor)
    assert not p.trust_email
    o = _prov("oidc")
    admin_identity._apply(o, admin_identity.ProviderFields(trust_email=True), actor)
    assert o.trust_email
    for kind in ("google", "github"):  # these say themselves whether an address is verified
        with pytest.raises(HTTPException):
            admin_identity._apply(_prov(kind), admin_identity.ProviderFields(trust_email=True), actor)


def test_match_by_email_defaults_and_updates():
    assert oidc.DEFAULT_MATCH_BY_EMAIL == {"oidc": False, "google": True, "microsoft": False, "github": True}
    p = _prov("oidc")
    changed = admin_identity._apply(p, admin_identity.ProviderFields(match_by_email=True), uuid.uuid4())
    assert p.match_by_email and changed == ["match_by_email"]
    out = admin_identity._out(p)
    assert out["match_by_email"] is True and out["trust_email"] is False
