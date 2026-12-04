# SPDX-License-Identifier: AGPL-3.0-or-later
"""SSO callback guards, one-time flow state, MFA accounting and admin input validation.

No database or Valkey: the state store is an in-memory fake and the callback is driven up to the
point where it would touch the database.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from virelo.api import deps
from virelo.api.routers import admin_identity, sso
from virelo.security.tokens import token_hash
from virelo.services import auth_state


class FakeStore:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int] = {}

    async def set(self, key: str, value: str, ex: int) -> None:
        self.data[key], self.ttl[key] = value, ex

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


async def test_callback_needs_the_browser_that_started_the_flow(app, store):
    await auth_state.put("sso", "st1", _flow("bind-secret"), 600)
    c = TestClient(app, follow_redirects=False)
    # A victim's browser opening an attacker's callback URL has no (or another) binding cookie.
    c.cookies.set("virelo_sso", "attackers-cookie")
    _, q = _location(c.get("/api/auth/sso/acme/callback", params={"code": "c", "state": "st1"}))
    assert q["sso_error"] == ["expired"]
    # The state was consumed by that attempt: it can't be retried with the right cookie either.
    c.cookies.set("virelo_sso", "bind-secret")
    _, q = _location(c.get("/api/auth/sso/acme/callback", params={"code": "c", "state": "st1"}))
    assert q["sso_error"] == ["expired"]


async def test_callback_rejects_slug_swap_and_reports_cancel(app, store):
    c = TestClient(app, follow_redirects=False)
    c.cookies.set("virelo_sso", "b")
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


def test_safe_next_only_allows_local_paths():
    assert sso.safe_next("/w/1?x=2") == "/w/1?x=2"
    for bad in (None, "", "https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)"):
        assert sso.safe_next(bad) == "/"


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
    from fastapi import HTTPException

    assert await deps.superadmin(_principal(totp=False, passkey=True, verified=True))
    with pytest.raises(HTTPException) as e:
        await deps.superadmin(_principal(totp=False, passkey=False, verified=True))
    assert e.value.detail["code"] == "mfa_setup_required"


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
