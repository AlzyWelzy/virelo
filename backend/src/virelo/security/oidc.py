# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign-in with OpenID Connect (generic, Google, Microsoft Entra) and GitHub OAuth.

Authorization-code flow with PKCE (S256), a one-time `state` and, for OpenID Connect, a `nonce` bound
into the ID token. ID tokens are verified locally against the provider's published keys: signature
(asymmetric algorithms only), issuer, audience, authorized party, expiry and nonce.

Every outbound request goes through the SSRF-safe transport used by the agent tools: provider URLs are
typed in by an administrator, and must not become a way to reach services inside the stack. All
provider URLs must be https.

Nothing here touches the database; `virelo.api.routers.sso` drives the flow.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx
import jwt

from virelo.agents.tools import _public_transport

KINDS = ("oidc", "google", "microsoft", "github")

DEFAULT_SCOPES = {
    "oidc": "openid email profile",
    "google": "openid email profile",
    "microsoft": "openid email profile",
    "github": "read:user user:email",
}

DISPLAY_NAMES = {"oidc": "Single sign-on", "google": "Google", "microsoft": "Microsoft", "github": "GitHub"}

# Asymmetric algorithms only: "none" and HMAC (keyed with the client secret) are never accepted.
ALLOWED_ALGS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
CLOCK_SKEW_S = 60
CACHE_TTL_S = 3600
HTTP_TIMEOUT_S = 10.0
# Whole request (connect, headers and body) must finish within this, however slowly the body trickles in.
HTTP_DEADLINE_S = 15.0
MAX_RESPONSE_BYTES = 512 * 1024

# Microsoft tenants that admit accounts from any tenant (or any personal account). In these, the email
# claim is whatever some tenant's administrator typed in, so it is never trusted ("nOAuth").
MS_MULTI_TENANT = frozenset({"", "common", "organizations", "consumers"})

# By default an address links to an existing account only where the provider verifies addresses itself.
DEFAULT_MATCH_BY_EMAIL = {"oidc": False, "google": True, "microsoft": False, "github": True}

GITHUB_ISSUER = "https://github.com"
MAX_SUBJECT_LEN = 255
MAX_EMAIL_LEN = 320
# Plain ASCII addresses only: no Unicode look-alikes or compatibility forms that could compare equal to
# (or be confused with) another account's address after some normalisation.
EMAIL_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+"
)

GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"
GITHUB_API = "https://api.github.com"


class SSOError(Exception):
    """A sign-in failure. `code` is safe to show (it selects a fixed message); `detail` is for logs."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ProviderConfig:
    kind: str
    client_id: str
    client_secret: str
    issuer: str = ""
    tenant: str = ""
    scopes: str = ""
    allowed_domains: tuple[str, ...] = ()
    trust_email: bool = False
    match_by_email: bool = False

    @property
    def scope(self) -> str:
        return self.scopes.strip() or DEFAULT_SCOPES[self.kind]


def trust_email_allowed(kind: str, tenant: str) -> bool:
    """`trust_email` is only meaningful where one organisation controls every account: a generic OIDC
    provider the administrator runs, or a single-tenant Microsoft app (tenant ID or domain)."""
    if kind == "oidc":
        return True
    return kind == "microsoft" and tenant.strip().lower() not in MS_MULTI_TENANT


@dataclass
class Endpoints:
    authorization_endpoint: str
    token_endpoint: str
    issuer: str = ""
    jwks_uri: str = ""
    userinfo_endpoint: str = ""
    token_auth_methods: list[str] = field(default_factory=lambda: ["client_secret_basic"])
    signing_algs: list[str] = field(default_factory=list)


@dataclass
class ExternalUser:
    subject: str
    email: str
    email_verified: bool
    name: str = ""
    claims: dict[str, Any] = field(default_factory=dict)
    # The validated `iss` (for Microsoft it names the tenant); identities are keyed on (issuer, subject).
    issuer: str = ""


# ---------------------------------------------------------------------------- helpers


def http_client() -> httpx.AsyncClient:
    """An HTTP client that can only reach public addresses and never follows redirects."""
    return httpx.AsyncClient(
        transport=_public_transport(),
        timeout=httpx.Timeout(HTTP_TIMEOUT_S),
        follow_redirects=False,
        trust_env=False,
        headers={
            "User-Agent": "Virelo-SSO/1.0 (self-hosted)",
            "Accept": "application/json",
            # Uncompressed, so the size cap on the body is also a cap on what gets decoded.
            "Accept-Encoding": "identity",
        },
    )


def pkce_pair() -> tuple[str, str]:
    """(code_verifier, S256 code_challenge) per RFC 7636."""
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def require_https(url: str, what: str) -> str:
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        raise SSOError("provider_misconfigured", f"{what} must be an https URL: {url!r}")
    return url


def normalize_issuer(issuer: str) -> str:
    return require_https(issuer.strip().rstrip("/"), "issuer")


def discovery_url(cfg: ProviderConfig) -> str:
    if cfg.kind == "google":
        return "https://accounts.google.com/.well-known/openid-configuration"
    if cfg.kind == "microsoft":
        tenant = (cfg.tenant or "common").strip()
        if not tenant.replace("-", "").replace(".", "").isalnum():
            raise SSOError("provider_misconfigured", "invalid Microsoft tenant")
        return f"https://login.microsoftonline.com/{quote(tenant, safe='')}/v2.0/.well-known/openid-configuration"
    if cfg.kind == "oidc":
        return normalize_issuer(cfg.issuer) + "/.well-known/openid-configuration"
    raise SSOError("provider_misconfigured", f"{cfg.kind} has no discovery document")


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower() if "@" in email else ""


def email_allowed(cfg: ProviderConfig, user: ExternalUser) -> bool:
    """With an allow-list, only verified addresses in the listed domains may sign in.

    For Google the account must also belong to one of those Google Workspace domains (`hd` claim): a
    consumer Google account can carry a verified address at any domain, which says nothing about the
    organisation still owning that mailbox.
    """
    if not cfg.allowed_domains:
        return True
    allowed = {d.lower() for d in cfg.allowed_domains}
    if cfg.kind == "google" and str(user.claims.get("hd") or "").lower() not in allowed:
        return False
    return user.email_verified and email_domain(user.email) in allowed


def clean_email(raw: Any) -> str:
    """A provider's address, lower-cased, or "" if it is unusable for matching (too long, not ASCII,
    malformed). Never truncated: a cut-off address could equal someone else's."""
    email = str(raw or "").strip()
    if not email or len(email) > MAX_EMAIL_LEN or not email.isascii() or not EMAIL_RE.fullmatch(email):
        return ""
    return email.lower()


def clean_subject(raw: Any) -> str:
    subject = str(raw or "")
    if not subject or len(subject) > MAX_SUBJECT_LEN:
        raise SSOError("invalid_id_token", f"subject is empty or longer than {MAX_SUBJECT_LEN} characters")
    return subject


_cache: dict[str, tuple[float, Any]] = {}


def clear_cache() -> None:
    _cache.clear()


async def _fetch(http: httpx.AsyncClient, method: str, url: str, **kw: Any) -> tuple[int, bytes]:
    """(status, body) with the body capped at MAX_RESPONSE_BYTES while it streams in, and the whole
    exchange bounded by HTTP_DEADLINE_S (a per-read timeout alone lets a slow server drip forever)."""
    require_https(url, "provider URL")
    try:
        async with asyncio.timeout(HTTP_DEADLINE_S), http.stream(method, url, **kw) as r:
            declared = r.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
                raise SSOError("provider_error", f"{url}: response too large")
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise SSOError("provider_error", f"{url}: response too large")
            return r.status_code, bytes(body)
    except TimeoutError as e:
        raise SSOError("provider_unreachable", f"{method} {url}: no complete answer in time") from e
    except (httpx.HTTPError, ValueError, OSError) as e:
        raise SSOError("provider_unreachable", f"{method} {url}: {e}") from e


async def _get_json(http: httpx.AsyncClient, url: str, *, headers: dict[str, str] | None = None) -> Any:
    status, body = await _fetch(http, "GET", url, headers=headers)
    return _json_body(status, body, url)


def _json_body(status: int, body: bytes, url: str) -> Any:
    if status >= 400:
        raise SSOError("provider_error", f"{url}: HTTP {status}")
    try:
        return json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SSOError("provider_error", f"{url}: not JSON") from e


async def _cached_json(http: httpx.AsyncClient, url: str, *, max_age: float = CACHE_TTL_S) -> Any:
    hit = _cache.get(url)
    if hit and time.monotonic() - hit[0] < max_age:
        return hit[1]
    data = await _get_json(http, url)
    _cache[url] = (time.monotonic(), data)
    return data


# ---------------------------------------------------------------------------- endpoints


async def endpoints(cfg: ProviderConfig, http: httpx.AsyncClient) -> Endpoints:
    if cfg.kind == "github":
        return Endpoints(authorization_endpoint=GITHUB_AUTHORIZE, token_endpoint=GITHUB_TOKEN)
    url = discovery_url(cfg)
    doc = await _cached_json(http, url)
    if not isinstance(doc, dict):
        raise SSOError("provider_error", "discovery document is not an object")
    issuer = str(doc.get("issuer") or "")
    if cfg.kind == "oidc" and issuer.rstrip("/") != normalize_issuer(cfg.issuer):
        raise SSOError("provider_misconfigured", f"discovery issuer {issuer!r} does not match {cfg.issuer!r}")
    try:
        ep = Endpoints(
            authorization_endpoint=require_https(
                str(doc["authorization_endpoint"]), "authorization_endpoint"
            ),
            token_endpoint=require_https(str(doc["token_endpoint"]), "token_endpoint"),
            issuer=issuer,
            jwks_uri=require_https(str(doc["jwks_uri"]), "jwks_uri"),
            userinfo_endpoint=str(doc.get("userinfo_endpoint") or ""),
            token_auth_methods=list(
                doc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
            ),
            signing_algs=list(doc.get("id_token_signing_alg_values_supported") or []),
        )
    except KeyError as e:
        raise SSOError("provider_error", f"discovery document lacks {e}") from e
    if not ep.issuer:
        raise SSOError("provider_error", "discovery document lacks issuer")
    if ep.userinfo_endpoint:
        require_https(ep.userinfo_endpoint, "userinfo_endpoint")
    return ep


def authorization_url(
    cfg: ProviderConfig, ep: Endpoints, *, redirect_uri: str, state: str, nonce: str, code_challenge: str
) -> str:
    params = {
        "response_type": "code",
        "client_id": cfg.client_id,
        "redirect_uri": redirect_uri,
        "scope": cfg.scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if cfg.kind != "github":
        params["nonce"] = nonce
    if cfg.kind == "google":
        params["prompt"] = "select_account"
    if cfg.kind == "github":
        params["allow_signup"] = "false"
    sep = "&" if "?" in ep.authorization_endpoint else "?"
    return f"{ep.authorization_endpoint}{sep}{urlencode(params)}"


# ---------------------------------------------------------------------------- code exchange


async def exchange_code(
    cfg: ProviderConfig,
    ep: Endpoints,
    http: httpx.AsyncClient,
    *,
    code: str,
    redirect_uri: str,
    code_verifier: str,
) -> dict[str, Any]:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": code_verifier,
    }
    headers = {"Accept": "application/json"}
    auth: httpx.BasicAuth | None = None
    if cfg.kind != "github" and "client_secret_basic" in ep.token_auth_methods:
        # RFC 6749 §2.3.1: form-encode the id and secret before Basic encoding.
        auth = httpx.BasicAuth(quote(cfg.client_id, safe=""), quote(cfg.client_secret, safe=""))
    else:
        form |= {"client_id": cfg.client_id, "client_secret": cfg.client_secret}
    require_https(ep.token_endpoint, "token_endpoint")
    status, raw = await _fetch(http, "POST", ep.token_endpoint, data=form, headers=headers, auth=auth)
    if status >= 400:
        raise SSOError("token_exchange_failed", f"token endpoint HTTP {status}")
    body = _json_body(status, raw, ep.token_endpoint)
    if not isinstance(body, dict) or body.get("error"):
        err = body.get("error") if isinstance(body, dict) else "invalid response"
        raise SSOError("token_exchange_failed", f"token endpoint error {err!r}")
    if not body.get("access_token"):
        raise SSOError("token_exchange_failed", "no access_token")
    if cfg.kind != "github" and not body.get("id_token"):
        raise SSOError("token_exchange_failed", "no id_token (is the openid scope enabled?)")
    return body


# ---------------------------------------------------------------------------- ID token


async def _jwks(http: httpx.AsyncClient, url: str, *, refresh: bool = False) -> list[dict[str, Any]]:
    doc = await _cached_json(http, url, max_age=60 if refresh else CACHE_TTL_S)
    keys = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(keys, list):
        raise SSOError("provider_error", "JWKS has no keys")
    return [k for k in keys if isinstance(k, dict)]


def _pick_key(keys: list[dict[str, Any]], kid: str | None, alg: str) -> dict[str, Any] | None:
    usable = [k for k in keys if k.get("use", "sig") == "sig" and k.get("alg", alg) == alg]
    if kid is not None:
        usable = [k for k in usable if k.get("kid") == kid]
    return usable[0] if len(usable) == 1 or (kid is not None and usable) else None


def expected_issuer(ep: Endpoints, unverified_claims: dict[str, Any]) -> str:
    # Microsoft's multi-tenant endpoints publish "https://login.microsoftonline.com/{tenantid}/v2.0".
    if "{tenantid}" in ep.issuer:
        tid = str(unverified_claims.get("tid") or "")
        if not tid or not tid.replace("-", "").isalnum():
            raise SSOError("invalid_id_token", "missing tid claim")
        return ep.issuer.replace("{tenantid}", tid)
    return ep.issuer


async def validate_id_token(
    cfg: ProviderConfig, ep: Endpoints, http: httpx.AsyncClient, id_token: str, *, nonce: str
) -> dict[str, Any]:
    try:
        header = jwt.get_unverified_header(id_token)
        unverified = jwt.decode(id_token, options={"verify_signature": False})
    except jwt.PyJWTError as e:
        raise SSOError("invalid_id_token", f"malformed: {e}") from e
    alg = str(header.get("alg") or "")
    if alg not in ALLOWED_ALGS or (ep.signing_algs and alg not in ep.signing_algs):
        raise SSOError("invalid_id_token", f"algorithm {alg!r} not allowed")
    kid = header.get("kid")
    jwk = _pick_key(await _jwks(http, ep.jwks_uri), kid, alg)
    if jwk is None:  # keys rotate: fetch again (at most once a minute)
        jwk = _pick_key(await _jwks(http, ep.jwks_uri, refresh=True), kid, alg)
    if jwk is None:
        raise SSOError("invalid_id_token", f"no signing key {kid!r}")
    try:
        key = jwt.PyJWK(jwk, algorithm=alg)
        claims = jwt.decode(
            id_token,
            key.key,
            algorithms=[alg],
            audience=cfg.client_id,
            issuer=expected_issuer(ep, unverified),
            leeway=CLOCK_SKEW_S,
            options={"require": ["iss", "aud", "sub", "exp", "iat"]},
        )
    except jwt.PyJWTError as e:
        raise SSOError("invalid_id_token", str(e)) from e
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != cfg.client_id:
        raise SSOError("invalid_id_token", "azp does not match the client id")
    if "azp" in claims and claims["azp"] != cfg.client_id:
        raise SSOError("invalid_id_token", "azp does not match the client id")
    if not hmac.compare_digest(str(claims.get("nonce") or ""), nonce):
        raise SSOError("invalid_id_token", "nonce mismatch")
    if not str(claims.get("sub") or ""):
        raise SSOError("invalid_id_token", "empty sub")
    return claims


def _truthy(v: Any) -> bool:
    return v is True or (isinstance(v, str) and v.lower() == "true")


def user_from_claims(cfg: ProviderConfig, claims: dict[str, Any], *, discovery_issuer: str) -> ExternalUser:
    """`discovery_issuer` is the issuer from the discovery document: Microsoft's multi-tenant endpoints
    publish the template ".../{tenantid}/v2.0", and then the administrator's trust_email never applies
    (any tenant could have minted the token, with any address in `email`)."""
    email = clean_email(claims.get("email"))
    trust = (
        cfg.trust_email and "{tenantid}" not in discovery_issuer and trust_email_allowed(cfg.kind, cfg.tenant)
    )
    verified = _truthy(claims.get("email_verified"))
    if cfg.kind == "microsoft":
        # Entra does not send email_verified. `xms_edov` (an optional claim) says the email's domain is
        # verified by the tenant; otherwise only an administrator's explicit trust in a single-tenant
        # app makes it verified. `preferred_username` (the UPN) is never used as an address.
        verified = _truthy(claims.get("xms_edov")) or trust
    elif trust:
        verified = True
    name = str(claims.get("name") or claims.get("preferred_username") or "")[:200]
    return ExternalUser(
        subject=clean_subject(claims.get("sub")),
        email=email,
        email_verified=verified and bool(email),
        name=name,
        claims=claims,
        issuer=str(claims.get("iss") or ""),
    )


async def _userinfo(ep: Endpoints, http: httpx.AsyncClient, access_token: str) -> dict[str, Any]:
    data = await _get_json(http, ep.userinfo_endpoint, headers={"Authorization": f"Bearer {access_token}"})
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------- GitHub


async def _github_user(http: httpx.AsyncClient, access_token: str) -> ExternalUser:
    h = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    profile = await _get_json(http, f"{GITHUB_API}/user", headers=h)
    emails = await _get_json(http, f"{GITHUB_API}/user/emails", headers=h)
    if not isinstance(profile, dict) or "id" not in profile:
        raise SSOError("provider_error", "GitHub user has no id")
    primary = next(
        (e for e in (emails if isinstance(emails, list) else []) if isinstance(e, dict) and e.get("primary")),
        None,
    )
    email = clean_email(primary.get("email")) if primary else ""
    verified = bool(primary and primary.get("verified") is True)
    return ExternalUser(
        subject=clean_subject(profile["id"]),
        email=email,
        email_verified=verified and bool(email),
        name=str(profile.get("name") or profile.get("login") or "")[:200],
        claims={"login": profile.get("login")},
        issuer=GITHUB_ISSUER,
    )


# ---------------------------------------------------------------------------- the whole callback


async def complete(
    cfg: ProviderConfig,
    http: httpx.AsyncClient,
    *,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    nonce: str,
) -> ExternalUser:
    """Exchange the code and return the verified external user."""
    ep = await endpoints(cfg, http)
    tokens = await exchange_code(
        cfg, ep, http, code=code, redirect_uri=redirect_uri, code_verifier=code_verifier
    )
    if cfg.kind == "github":
        return await _github_user(http, str(tokens["access_token"]))
    claims = await validate_id_token(cfg, ep, http, str(tokens["id_token"]), nonce=nonce)
    if not claims.get("email") and ep.userinfo_endpoint:
        info = await _userinfo(ep, http, str(tokens["access_token"]))
        if str(info.get("sub") or "") == str(claims["sub"]):  # OIDC core §5.3.2
            claims = {
                **info,
                **claims,
                "email": info.get("email"),
                "email_verified": info.get("email_verified"),
            }
    return user_from_claims(cfg, claims, discovery_issuer=ep.issuer)
