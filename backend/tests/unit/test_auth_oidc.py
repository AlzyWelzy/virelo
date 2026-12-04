# SPDX-License-Identifier: AGPL-3.0-or-later
"""OpenID Connect / OAuth sign-in against an in-process fake identity provider.

The fake IdP serves discovery, JWKS, token and userinfo endpoints through httpx.MockTransport and signs
ID tokens with a key generated per test, so every check (signature, iss, aud, azp, exp, nonce, PKCE,
client authentication) is exercised for real.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from virelo.security import oidc

ISSUER = "https://idp.example.com/realms/acme"
CLIENT_ID = "virelo-client"
SECRET = "s3cr3t/with+special&chars"
REDIRECT = "https://virelo.example.org/api/auth/sso/acme/callback"


@pytest.fixture(autouse=True)
def _clean_cache():
    oidc.clear_cache()
    yield
    oidc.clear_cache()


@dataclass
class FakeIdP:
    issuer: str = ISSUER
    key: Any = field(default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048))
    kid: str = "k1"
    alg: str = "RS256"
    discovery_issuer: str | None = None
    claims: dict[str, Any] = field(default_factory=dict)
    nonce: str = ""
    expected_verifier: str = ""
    auth_methods: list[str] = field(default_factory=lambda: ["client_secret_basic", "client_secret_post"])
    userinfo: dict[str, Any] | None = None
    token_error: str | None = None
    id_token_override: str | None = None
    requests: list[httpx.Request] = field(default_factory=list)
    jwks_fetches: int = 0

    def jwk(self) -> dict[str, Any]:
        k = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {**k, "kid": self.kid, "use": "sig", "alg": self.alg}

    def id_token(self) -> str:
        now = int(time.time())
        payload = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "sub": "user-123",
            "iat": now,
            "exp": now + 300,
            "nonce": self.nonce,
            "email": "Alice@Example.org",
            "email_verified": True,
            "name": "Alice Example",
        } | self.claims
        payload = {k: v for k, v in payload.items() if v is not None}
        return jwt.encode(payload, self.key, algorithm=self.alg, headers={"kid": self.kid})

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": self.discovery_issuer or self.issuer,
                    "authorization_endpoint": f"{self.issuer}/protocol/openid-connect/auth",
                    "token_endpoint": f"{self.issuer}/protocol/openid-connect/token",
                    "userinfo_endpoint": f"{self.issuer}/protocol/openid-connect/userinfo",
                    "jwks_uri": f"{self.issuer}/protocol/openid-connect/certs",
                    "token_endpoint_auth_methods_supported": self.auth_methods,
                    "id_token_signing_alg_values_supported": ["RS256", "ES256"],
                },
            )
        if url.endswith("/certs"):
            self.jwks_fetches += 1
            return httpx.Response(200, json={"keys": [self.jwk()]})
        if url.endswith("/token") and request.method == "POST":
            form = parse_qs(request.content.decode())
            if self.token_error:
                return httpx.Response(400, json={"error": self.token_error})
            if form.get("code_verifier", [""])[0] != self.expected_verifier:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": "at-xyz",
                    "token_type": "Bearer",
                    "id_token": self.id_token_override or self.id_token(),
                },
            )
        if url.endswith("/userinfo"):
            return httpx.Response(200, json=self.userinfo or {})
        return httpx.Response(404)


def _cfg(**kw) -> oidc.ProviderConfig:
    base = {"kind": "oidc", "client_id": CLIENT_ID, "client_secret": SECRET, "issuer": ISSUER + "/"}
    return oidc.ProviderConfig(**(base | kw))


async def _run(
    idp: FakeIdP, cfg: oidc.ProviderConfig | None = None, *, nonce: str = "n-1"
) -> oidc.ExternalUser:
    cfg = cfg or _cfg()
    verifier, _ = oidc.pkce_pair()
    idp.expected_verifier, idp.nonce = verifier, idp.nonce or nonce
    async with httpx.AsyncClient(transport=httpx.MockTransport(idp.handler)) as http:
        return await oidc.complete(
            cfg, http, code="code-abc", redirect_uri=REDIRECT, code_verifier=verifier, nonce=nonce
        )


# ---------------------------------------------------------------------------- request side


def test_pkce_pair_is_s256():
    verifier, challenge = oidc.pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected
    assert oidc.pkce_pair()[0] != verifier


async def test_authorization_url_carries_state_nonce_and_pkce():
    idp = FakeIdP()
    async with httpx.AsyncClient(transport=httpx.MockTransport(idp.handler)) as http:
        ep = await oidc.endpoints(_cfg(), http)
    url = oidc.authorization_url(
        _cfg(), ep, redirect_uri=REDIRECT, state="st", nonce="nn", code_challenge="cc"
    )
    p = urlparse(url)
    q = {k: v[0] for k, v in parse_qs(p.query).items()}
    assert f"{p.scheme}://{p.netloc}{p.path}" == f"{ISSUER}/protocol/openid-connect/auth"
    assert q == {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "scope": "openid email profile",
        "state": "st",
        "nonce": "nn",
        "code_challenge": "cc",
        "code_challenge_method": "S256",
    }


async def test_github_has_fixed_endpoints_and_no_nonce():
    cfg = _cfg(kind="github", issuer="")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as http:
        ep = await oidc.endpoints(cfg, http)
    url = oidc.authorization_url(cfg, ep, redirect_uri=REDIRECT, state="s", nonce="n", code_challenge="c")
    q = parse_qs(urlparse(url).query)
    assert url.startswith(oidc.GITHUB_AUTHORIZE)
    assert (
        "nonce" not in q and q["code_challenge_method"] == ["S256"] and q["scope"] == ["read:user user:email"]
    )


def test_discovery_urls():
    assert oidc.discovery_url(_cfg(kind="google")).startswith("https://accounts.google.com/")
    assert oidc.discovery_url(_cfg(kind="microsoft", tenant="")) == (
        "https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration"
    )
    assert "/contoso.onmicrosoft.com/v2.0/" in oidc.discovery_url(
        _cfg(kind="microsoft", tenant="contoso.onmicrosoft.com")
    )
    with pytest.raises(oidc.SSOError):
        oidc.discovery_url(_cfg(kind="microsoft", tenant="../evil"))
    assert oidc.discovery_url(_cfg()) == f"{ISSUER}/.well-known/openid-configuration"
    for bad in ("http://idp.example.com", "https://user:pw@idp.example.com", "ftp://x", "idp.example.com"):
        with pytest.raises(oidc.SSOError):
            oidc.discovery_url(_cfg(issuer=bad))


# ---------------------------------------------------------------------------- happy path


async def test_full_flow_validates_and_returns_user():
    idp = FakeIdP()
    user = await _run(idp)
    assert user.subject == "user-123"
    assert user.email == "alice@example.org" and user.email_verified and user.name == "Alice Example"
    token_req = next(r for r in idp.requests if str(r.url).endswith("/token"))
    form = parse_qs(token_req.content.decode())
    assert form["grant_type"] == ["authorization_code"] and form["code"] == ["code-abc"]
    assert form["redirect_uri"] == [REDIRECT]
    assert "client_secret" not in form  # client_secret_basic: in the header, form-encoded first
    auth = base64.b64decode(token_req.headers["authorization"].split()[1]).decode()
    assert auth == "virelo-client:s3cr3t%2Fwith%2Bspecial%26chars"


async def test_client_secret_post_when_basic_unsupported():
    idp = FakeIdP(auth_methods=["client_secret_post"])
    await _run(idp)
    token_req = next(r for r in idp.requests if str(r.url).endswith("/token"))
    form = parse_qs(token_req.content.decode())
    assert form["client_id"] == [CLIENT_ID] and form["client_secret"] == [SECRET]
    assert "authorization" not in token_req.headers


async def test_es256_keys_work():
    idp = FakeIdP(key=ec.generate_private_key(ec.SECP256R1()), alg="ES256")
    idp.jwk = lambda: {  # type: ignore[method-assign]
        **json.loads(jwt.algorithms.ECAlgorithm.to_jwk(idp.key.public_key())),
        "kid": idp.kid,
        "use": "sig",
    }
    assert (await _run(idp)).subject == "user-123"


async def test_key_rotation_refetches_jwks_once():
    idp = FakeIdP()
    await _run(idp)
    assert idp.jwks_fetches == 1
    idp.key, idp.kid = rsa.generate_private_key(public_exponent=65537, key_size=2048), "k2"
    oidc._cache[f"{ISSUER}/protocol/openid-connect/certs"] = (time.monotonic() - 120, {"keys": []})
    assert (await _run(idp)).subject == "user-123"
    assert idp.jwks_fetches == 2


# ---------------------------------------------------------------------------- ID token checks


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://evil.example.com"},
        {"aud": "someone-else"},
        {"aud": [CLIENT_ID, "other"], "azp": "other"},
        {"azp": "other"},
        {"exp": int(time.time()) - 3600},
        {"iat": None},
        {"sub": None},
        {"nonce": "replayed-nonce"},
    ],
    ids=["iss", "aud", "multi-aud-azp", "azp", "expired", "no-iat", "no-sub", "nonce"],
)
async def test_id_token_rejections(claims):
    idp = FakeIdP(claims=claims, nonce=claims.get("nonce") or "")
    with pytest.raises(oidc.SSOError) as e:
        await _run(idp)
    assert e.value.code == "invalid_id_token"


async def test_multi_audience_with_matching_azp_is_accepted():
    idp = FakeIdP(claims={"aud": [CLIENT_ID, "other"], "azp": CLIENT_ID})
    assert (await _run(idp)).subject == "user-123"


async def test_clock_skew_tolerated():
    idp = FakeIdP(claims={"exp": int(time.time()) - 30})
    assert (await _run(idp)).subject == "user-123"


async def test_signature_by_wrong_key_rejected():
    idp = FakeIdP()
    real_key = idp.key
    forged = FakeIdP(key=rsa.generate_private_key(public_exponent=65537, key_size=2048))
    forged.nonce = "n-1"
    idp.id_token_override = forged.id_token()
    idp.key = real_key
    with pytest.raises(oidc.SSOError) as e:
        await _run(idp)
    assert e.value.code == "invalid_id_token"


@pytest.mark.parametrize("alg", ["none", "HS256"])
async def test_unsafe_algorithms_rejected(alg):
    idp = FakeIdP()
    now = int(time.time())
    payload = {"iss": ISSUER, "aud": CLIENT_ID, "sub": "x", "iat": now, "exp": now + 60, "nonce": "n-1"}
    # HS256 keyed with the client secret: the classic algorithm-confusion forgery.
    idp.id_token_override = jwt.encode(payload, SECRET * 2 if alg == "HS256" else None, algorithm=alg)
    with pytest.raises(oidc.SSOError) as e:
        await _run(idp)
    assert e.value.code == "invalid_id_token"


async def test_unknown_kid_rejected():
    idp = FakeIdP()
    other = FakeIdP(kid="unknown")
    other.nonce = "n-1"
    idp.id_token_override = other.id_token()
    with pytest.raises(oidc.SSOError) as e:
        await _run(idp)
    assert e.value.code == "invalid_id_token"


# ---------------------------------------------------------------------------- provider errors


async def test_discovery_issuer_mismatch_is_refused():
    idp = FakeIdP(discovery_issuer="https://idp.example.com/realms/other")
    with pytest.raises(oidc.SSOError) as e:
        await _run(idp)
    assert e.value.code == "provider_misconfigured"


async def test_token_errors_and_pkce_mismatch():
    idp = FakeIdP(token_error="invalid_grant")
    with pytest.raises(oidc.SSOError) as e:
        await _run(idp)
    assert e.value.code == "token_exchange_failed"
    idp = FakeIdP()
    async with httpx.AsyncClient(transport=httpx.MockTransport(idp.handler)) as http:
        idp.expected_verifier = "the-right-one"
        with pytest.raises(oidc.SSOError) as e:
            await oidc.complete(
                _cfg(), http, code="c", redirect_uri=REDIRECT, code_verifier="wrong", nonce="n"
            )
    assert e.value.code == "token_exchange_failed"


async def test_non_https_endpoints_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/auth",
                "token_endpoint": "http://idp.example.com/token",
                "jwks_uri": f"{ISSUER}/certs",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(oidc.SSOError) as e:
            await oidc.endpoints(_cfg(), http)
    assert e.value.code == "provider_misconfigured"


async def test_real_client_refuses_internal_addresses():
    """The production client uses the SSRF-safe transport: an issuer on a private address is refused."""
    cfg = _cfg(issuer="https://127.0.0.1:8443/realms/x")
    async with oidc.http_client() as http:
        with pytest.raises(oidc.SSOError) as e:
            await oidc.endpoints(cfg, http)
    assert e.value.code == "provider_unreachable"


# ---------------------------------------------------------------------------- claims → user


async def test_userinfo_fills_missing_email_only_for_the_same_subject():
    idp = FakeIdP(claims={"email": None, "email_verified": None},
                  userinfo={"sub": "user-123", "email": "bob@example.org", "email_verified": True})  # fmt: skip
    u = await _run(idp)
    assert u.email == "bob@example.org" and u.email_verified
    oidc.clear_cache()  # a new fake IdP with a new key under the same kid
    idp = FakeIdP(claims={"email": None, "email_verified": None},
                  userinfo={"sub": "someone-else", "email": "bob@example.org", "email_verified": True})  # fmt: skip
    u = await _run(idp)
    assert u.email == "" and not u.email_verified


async def test_unverified_email_is_reported_unverified():
    u = await _run(FakeIdP(claims={"email_verified": False}))
    assert u.email == "alice@example.org" and not u.email_verified
    oidc.clear_cache()
    u = await _run(FakeIdP(claims={"email_verified": "true"}))  # some IdPs send strings
    assert u.email_verified


async def test_microsoft_multi_tenant_issuer_and_email_verification():
    tid = "9f0c3a2e-1111-4a4a-8888-123456789abc"
    ms_issuer = "https://login.microsoftonline.com/{tenantid}/v2.0"
    idp = FakeIdP(issuer=f"https://login.microsoftonline.com/{tid}/v2.0", discovery_issuer=ms_issuer,
                  claims={"tid": tid, "email_verified": None})  # fmt: skip
    # Discovery and keys are served from the tenant-specific host the fake answers for.
    original = idp.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if "/common/v2.0/.well-known" in str(request.url):
            resp = original(httpx.Request("GET", f"{idp.issuer}/.well-known/openid-configuration"))
            doc = resp.json()
            doc["issuer"] = ms_issuer
            return httpx.Response(200, json=doc)
        return original(request)

    idp.handler = handler  # type: ignore[method-assign]
    cfg = _cfg(kind="microsoft", issuer="", tenant="common")
    u = await _run(idp, cfg)
    assert u.subject == "user-123" and not u.email_verified  # Entra sends no email_verified
    idp.claims = {"tid": tid, "email_verified": None, "xms_edov": True}
    assert (await _run(idp, cfg)).email_verified
    idp.claims = {"tid": tid, "email_verified": None}
    assert (
        await _run(idp, _cfg(kind="microsoft", issuer="", tenant="common", trust_email=True))
    ).email_verified
    # A token from another tenant must name that tenant in iss too.
    idp.claims = {"tid": "00000000-0000-0000-0000-000000000000", "email_verified": None}
    with pytest.raises(oidc.SSOError):
        await _run(idp, cfg)


async def test_github_user_uses_primary_verified_email():
    def handler(verified: bool):
        def h(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == oidc.GITHUB_TOKEN:
                form = parse_qs(request.content.decode())
                assert form["client_secret"] == [SECRET] and form["code_verifier"] == ["v"]
                return httpx.Response(200, json={"access_token": "gho_x", "token_type": "bearer"})
            if url == f"{oidc.GITHUB_API}/user":
                assert request.headers["authorization"] == "Bearer gho_x"
                return httpx.Response(200, json={"id": 42, "login": "octo", "name": None})
            if url == f"{oidc.GITHUB_API}/user/emails":
                return httpx.Response(
                    200,
                    json=[
                        {"email": "secondary@example.org", "primary": False, "verified": True},
                        {"email": "Octo@Example.org", "primary": True, "verified": verified},
                    ],
                )
            return httpx.Response(404)

        return h

    cfg = _cfg(kind="github", issuer="")
    for verified in (True, False):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler(verified))) as http:
            u = await oidc.complete(cfg, http, code="c", redirect_uri=REDIRECT, code_verifier="v", nonce="")
        assert (u.subject, u.email, u.name, u.email_verified) == ("42", "octo@example.org", "octo", verified)


async def test_github_error_in_200_response():
    def h(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "bad_verification_code"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(h)) as http:
        with pytest.raises(oidc.SSOError) as e:
            await oidc.complete(
                _cfg(kind="github", issuer=""),
                http,
                code="c",
                redirect_uri=REDIRECT,
                code_verifier="v",
                nonce="",
            )
    assert e.value.code == "token_exchange_failed"


def test_allowed_domains():
    cfg = _cfg(allowed_domains=("example.org", "Corp.Example"))
    ok = oidc.ExternalUser(subject="s", email="a@corp.example", email_verified=True)
    assert oidc.email_allowed(cfg, ok)
    assert not oidc.email_allowed(
        cfg, oidc.ExternalUser(subject="s", email="a@corp.example", email_verified=False)
    )
    assert not oidc.email_allowed(
        cfg, oidc.ExternalUser(subject="s", email="a@evil.org", email_verified=True)
    )
    assert not oidc.email_allowed(
        cfg, oidc.ExternalUser(subject="s", email="a@sub.example.org", email_verified=True)
    )
    assert not oidc.email_allowed(cfg, oidc.ExternalUser(subject="s", email="", email_verified=True))
    assert oidc.email_allowed(_cfg(), oidc.ExternalUser(subject="s", email="", email_verified=False))
