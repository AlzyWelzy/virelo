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


TID = "9f0c3a2e-1111-4a4a-8888-123456789abc"
MS_TEMPLATE = "https://login.microsoftonline.com/{tenantid}/v2.0"


def _ms_idp(*, single_tenant: bool, claims: dict[str, Any]) -> FakeIdP:
    """Entra: tokens are issued by the tenant-specific issuer; the multi-tenant endpoints (common,
    organizations, consumers) publish the "{tenantid}" template as the discovery issuer."""
    return FakeIdP(
        issuer=f"https://login.microsoftonline.com/{TID}/v2.0",
        discovery_issuer=None if single_tenant else MS_TEMPLATE,
        claims={"tid": TID, "email_verified": None} | claims,
    )


def _ms(tenant: str, **kw) -> oidc.ProviderConfig:
    return _cfg(kind="microsoft", issuer="", tenant=tenant, **kw)


async def test_microsoft_multi_tenant_issuer_and_email_verification():
    idp = _ms_idp(single_tenant=False, claims={})
    cfg = _ms("common")
    u = await _run(idp, cfg)
    assert u.subject == "user-123" and not u.email_verified  # Entra sends no email_verified
    assert u.issuer == f"https://login.microsoftonline.com/{TID}/v2.0"  # identities are keyed on the tenant
    idp.claims = {"tid": TID, "email_verified": None, "xms_edov": True}
    assert (await _run(idp, cfg)).email_verified
    # A token from another tenant must name that tenant in iss too.
    idp.claims = {"tid": "00000000-0000-0000-0000-000000000000", "email_verified": None}
    with pytest.raises(oidc.SSOError):
        await _run(idp, cfg)


@pytest.mark.parametrize("tenant", ["common", "organizations", "consumers", ""])
async def test_nOAuth_trust_email_is_ignored_for_multi_tenant_microsoft(tenant):
    """Any Entra tenant's administrator can set `email` (or the UPN) of their own users to the address of
    someone else's Virelo account. On a multi-tenant app that address must never count as verified, even
    if the provider row says trust_email (the admin API refuses that combination)."""
    idp = _ms_idp(single_tenant=False, claims={"email": "victim@corp.example"})
    u = await _run(idp, _ms(tenant, trust_email=True))
    assert u.email == "victim@corp.example" and not u.email_verified
    # No UPN fallback either: preferred_username is not an email address anyone verified.
    oidc.clear_cache()
    idp = _ms_idp(single_tenant=False, claims={"email": None, "preferred_username": "victim@corp.example"})
    u = await _run(idp, _ms(tenant, trust_email=True))
    assert u.email == "" and not u.email_verified


async def test_trust_email_applies_to_a_single_tenant_microsoft_app():
    idp = _ms_idp(single_tenant=True, claims={"email": "Alice@Corp.Example"})
    u = await _run(idp, _ms(TID, trust_email=True))
    assert u.email == "alice@corp.example" and u.email_verified
    oidc.clear_cache()
    assert not (await _run(idp, _ms(TID))).email_verified  # without trust: unverified
    # Even single-tenant, the UPN is not used as an address.
    oidc.clear_cache()
    idp = _ms_idp(single_tenant=True, claims={"email": None, "preferred_username": "alice@corp.example"})
    u = await _run(idp, _ms(TID, trust_email=True))
    assert u.email == "" and not u.email_verified


def test_trust_email_allowed_only_for_single_organisation_providers():
    assert oidc.trust_email_allowed("oidc", "")
    assert oidc.trust_email_allowed("microsoft", TID)
    assert oidc.trust_email_allowed("microsoft", "contoso.onmicrosoft.com")
    for tenant in ("", "common", "Organizations", " consumers "):
        assert not oidc.trust_email_allowed("microsoft", tenant)
    assert not oidc.trust_email_allowed("google", "")
    assert not oidc.trust_email_allowed("github", "")


def test_user_from_claims_ignores_trust_for_a_tenant_template_issuer():
    """Defence in depth: even a generic OIDC provider pointed at a multi-tenant issuer gets no trust."""
    claims = {"sub": "s", "iss": "https://x.example/t/v2.0", "email": "a@example.org"}
    cfg = _cfg(trust_email=True)
    assert oidc.user_from_claims(cfg, claims, discovery_issuer="https://x.example/t/v2.0").email_verified
    assert not oidc.user_from_claims(cfg, claims, discovery_issuer=MS_TEMPLATE).email_verified


# ---------------------------------------------------------------------------- claim hygiene


async def test_oversize_subject_is_rejected_not_truncated():
    with pytest.raises(oidc.SSOError) as e:
        await _run(FakeIdP(claims={"sub": "x" * 256}))
    assert e.value.code == "invalid_id_token"
    oidc.clear_cache()
    assert (await _run(FakeIdP(claims={"sub": "x" * 255}))).subject == "x" * 255


@pytest.mark.parametrize(
    "email",
    [
        "a" * 64 + "@" + "b" * 250 + ".example",  # longer than 320
        "x" * 65 + "@example.org",  # local part longer than 64
        "\u0430lice@example.org",  # Cyrillic a
        "\uff41lice@example.org",  # fullwidth a (NFKC would turn it into ASCII)
        "alice@ex\u0430mple.org",
        "ali\tce@example.org",  # control character
        "not-an-address",
        "a@b",
        "alice@@example.org",
    ],
)
def test_unusable_emails_are_dropped(email):
    u = oidc.user_from_claims(
        _cfg(), {"sub": "s", "email": email, "email_verified": True}, discovery_issuer=ISSUER
    )
    assert u.email == "" and not u.email_verified


def test_clean_email_keeps_ordinary_addresses():
    assert oidc.clean_email("  O'Brien+tag@Mail.Example.ORG ") == "o'brien+tag@mail.example.org"
    assert oidc.clean_email(None) == ""


async def test_github_oversize_id_is_rejected():
    def h(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == oidc.GITHUB_TOKEN:
            return httpx.Response(200, json={"access_token": "gho_x"})
        if url == f"{oidc.GITHUB_API}/user":
            return httpx.Response(200, json={"id": "9" * 300, "login": "octo"})
        return httpx.Response(200, json=[{"email": "o@example.org", "primary": True, "verified": True}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(h)) as http:
        with pytest.raises(oidc.SSOError):
            await oidc.complete(
                _cfg(kind="github", issuer=""),
                http,
                code="c",
                redirect_uri=REDIRECT,
                code_verifier="v",
                nonce="",
            )


# ---------------------------------------------------------------------------- response limits


class _Drip(httpx.AsyncByteStream):
    def __init__(self, chunk: bytes, times: int, delay: float = 0.0) -> None:
        self.chunk, self.times, self.delay = chunk, times, delay

    async def __aiter__(self):
        import asyncio

        for _ in range(self.times):
            if self.delay:
                await asyncio.sleep(self.delay)
            yield self.chunk


async def test_oversize_body_is_cut_off_while_streaming():
    seen = {"chunks": 0}

    class Counting(_Drip):
        async def __aiter__(self):
            async for c in super().__aiter__():
                seen["chunks"] += 1
                yield c

    # No Content-Length: the size is only known by reading, so reading must stop at the cap.
    big = Counting(b"x" * 65536, 1000)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=big))
    ) as http:
        with pytest.raises(oidc.SSOError) as e:
            await oidc.endpoints(_cfg(), http)
    assert e.value.code == "provider_error" and "too large" in e.value.detail
    assert seen["chunks"] <= oidc.MAX_RESPONSE_BYTES // 65536 + 1

    declared = httpx.Response(
        200, headers={"content-length": str(oidc.MAX_RESPONSE_BYTES + 1)}, content=b"{}"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: declared)) as http:
        with pytest.raises(oidc.SSOError) as e:
            await oidc.endpoints(_cfg(), http)
    assert "too large" in e.value.detail


async def test_slow_drip_hits_the_overall_deadline(monkeypatch):
    monkeypatch.setattr(oidc, "HTTP_DEADLINE_S", 0.3)
    slow = _Drip(b" ", 100, delay=0.05)  # each read is quick; the whole answer never finishes in time
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=slow))
    ) as http:
        with pytest.raises(oidc.SSOError) as e:
            await oidc.endpoints(_cfg(), http)
    assert e.value.code == "provider_unreachable"


def test_production_client_asks_for_uncompressed_answers():
    assert oidc.http_client().headers["accept-encoding"] == "identity"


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
        assert u.issuer == oidc.GITHUB_ISSUER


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


def test_google_allowed_domains_require_the_workspace_hd_claim():
    """A consumer Google account can carry a verified address at any domain; only `hd` says the account
    belongs to that Google Workspace organisation."""
    cfg = _cfg(kind="google", issuer="", allowed_domains=("corp.example",))

    def user(**claims) -> oidc.ExternalUser:
        return oidc.ExternalUser(subject="s", email="a@corp.example", email_verified=True, claims=claims)

    assert oidc.email_allowed(cfg, user(hd="corp.example"))
    assert oidc.email_allowed(cfg, user(hd="Corp.Example"))
    assert not oidc.email_allowed(cfg, user())  # consumer account
    assert not oidc.email_allowed(cfg, user(hd="other.example"))
    assert oidc.email_allowed(_cfg(kind="google", issuer=""), user())  # no allow-list: hd not needed
