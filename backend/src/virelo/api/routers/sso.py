# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign-in with external identity providers, and linking them to an account.

Flow (authorization code + PKCE + state + nonce):

1. `GET /api/auth/sso/{slug}/start` (or `POST /api/auth/identities/link` when signed in) stores the
   state, nonce, PKCE verifier and mode in Valkey for 10 minutes, sets a short-lived browser-binding
   cookie (one per flow, so parallel tabs don't clobber each other) and sends the browser to the provider.
2. `GET /api/auth/sso/{slug}/callback` requires the binding cookie from the same browser (stops login
   CSRF and stolen callback URLs) before it takes the state once (GETDEL), so a request without the
   cookie can't burn someone else's flow. It then exchanges the code and validates the ID token (see
   `virelo.security.oidc`).
3. The account is chosen:
   - an identity already linked to (provider, issuer, subject) signs in that account;
   - otherwise, if the provider is set to match existing accounts by email, a verified email links to
     the existing account with that address (never an unverified one, never an administrator, never an
     account whose own address was never confirmed unless it is still waiting for that confirmation);
     the account owner is emailed;
   - otherwise a new account follows the installation's sign-up mode: open → active,
     approval → waits for an administrator, invite → refused.
   Account status (pending, suspended, rejected) is enforced as for password sign-in, and accounts
   with TOTP or a passkey still have to complete MFA: an identity provider is one factor.

Errors end in a redirect with a fixed `sso_error` code; provider responses are never reflected.
"""

from __future__ import annotations

import hmac
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virelo.api.deps import (
    Principal,
    client_ip,
    current_principal,
    load_principal,
    rate_limit,
    user_has_passkey,
)
from virelo.api.routers.auth import (
    STATUS_MESSAGES,
    create_session,
    ensure_personal_workspace,
    notify_after_commit,
    send_email,
    signup_mode,
)
from virelo.collab.maintenance import cancel_deletion_on_login
from virelo.config import get_settings
from virelo.db import db_session, set_actor
from virelo.db.models import ApiKey, EmailToken, Session, User, UserStatus
from virelo.db.models_auth import IdentityProvider, Passkey, UserIdentity
from virelo.security import crypto, oidc
from virelo.security.tokens import new_token, token_hash
from virelo.services import auth_state
from virelo.services.audit import audit

log = logging.getLogger("virelo.sso")
router = APIRouter(prefix="/auth", tags=["sso"])

BIND_COOKIE_PREFIX = "virelo_sso_"
BIND_PATH = "/api/auth/sso"
FLOW_TTL_S = 600
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
# Browsers drop tab / CR / LF inside URLs and read a backslash as "/": "/<TAB>/evil.example" would become
# "//evil.example", another site. Any control character or backslash in `next` is refused.
_UNSAFE_NEXT = re.compile(r"[\x00-\x1f\x7f\\]")

# Provider-side failures collapse into one user-facing code; details go to the log only.
_PUBLIC_CODES = {"provider_unreachable": "sso_failed", "provider_error": "sso_failed",
                 "provider_misconfigured": "sso_failed", "token_exchange_failed": "sso_failed",
                 "invalid_id_token": "sso_failed"}  # fmt: skip


# ---------------------------------------------------------------------------- helpers


def provider_secret_purpose(provider_id: uuid.UUID) -> str:
    return f"idp:{provider_id}"


def redirect_uri(slug: str) -> str:
    return f"{get_settings().public_url.rstrip('/')}/api/auth/sso/{slug}/callback"


def is_usable(p: IdentityProvider) -> bool:
    return bool(p.enabled and p.client_id and p.client_secret_enc and (p.kind.value != "oidc" or p.issuer))


def to_config(p: IdentityProvider) -> oidc.ProviderConfig:
    secret = (
        crypto.decrypt_str(p.client_secret_enc, provider_secret_purpose(p.id)) if p.client_secret_enc else ""
    )
    return oidc.ProviderConfig(
        kind=p.kind.value,
        client_id=p.client_id,
        client_secret=secret,
        issuer=p.issuer,
        tenant=p.tenant,
        scopes=p.scopes,
        allowed_domains=tuple(p.allowed_domains or ()),
        trust_email=p.trust_email,
        match_by_email=p.match_by_email,
    )


def safe_next(value: str | None, fallback: str = "/") -> str:
    """Only same-origin relative paths; mirrors the web app's safeNext()."""
    if not value or len(value) > 500 or _UNSAFE_NEXT.search(value):
        return fallback
    value = value.strip()
    if not value.startswith("/") or value.startswith("//"):
        return fallback
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return fallback
    return value


def bind_cookie(state: str) -> str:
    """The browser-binding cookie's name for one flow (derived from its state, not revealing it)."""
    return BIND_COOKIE_PREFIX + token_hash(state)[:16]


def _base() -> str:
    return get_settings().public_url.rstrip("/")


def login_redirect(error: str | None = None, *, next_path: str = "/") -> RedirectResponse:
    params = {"sso_error": error} if error else {}
    if next_path != "/":
        params["next"] = next_path
    qs = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"{_base()}/login{qs}", status_code=303)


def settings_redirect(*, linked: str | None = None, error: str | None = None) -> RedirectResponse:
    params = {"linked": linked} if linked else {"link_error": error or "sso_failed"}
    return RedirectResponse(f"{_base()}/settings?{urlencode(params)}#connected-accounts", status_code=303)


def _clear_bind_cookie(r: Response, state: str) -> Response:
    if state:
        r.delete_cookie(bind_cookie(state), path=BIND_PATH)
    return r


def _bound(flow: dict | None, bind: str) -> bool:
    return bool(flow and bind and hmac.compare_digest(token_hash(bind), str(flow.get("bind"))))


async def _provider_by_slug(s: AsyncSession, slug: str) -> IdentityProvider | None:
    if not SLUG_RE.match(slug):
        return None
    return await s.scalar(select(IdentityProvider).where(IdentityProvider.slug == slug))


async def _begin(
    request: Request, response: Response, slug: str, *, mode: str, user_id: uuid.UUID | None, next_path: str
) -> str:
    """Store the flow, bind it to this browser and return the provider's authorization URL."""
    async with db_session() as s:
        p = await _provider_by_slug(s, slug)
        if not p or not is_usable(p):
            raise oidc.SSOError("provider_unavailable")
        cfg, pid = to_config(p), p.id
    state, nonce, bind = new_token(), new_token(), new_token()
    verifier, challenge = oidc.pkce_pair()
    async with oidc.http_client() as http:
        ep = await oidc.endpoints(cfg, http)
    url = oidc.authorization_url(
        cfg, ep, redirect_uri=redirect_uri(slug), state=state, nonce=nonce, code_challenge=challenge
    )
    await auth_state.put(
        "sso",
        state,
        {
            "provider_id": str(pid),
            "slug": slug,
            "nonce": nonce,
            "verifier": verifier,
            "mode": mode,
            "user_id": str(user_id) if user_id else None,
            "next": next_path,
            "bind": token_hash(bind),
        },
        FLOW_TTL_S,
    )
    response.set_cookie(
        bind_cookie(state),
        bind,
        max_age=FLOW_TTL_S,
        httponly=True,
        secure=get_settings().secure_cookies,
        samesite="lax",  # sent on the provider's top-level redirect back to us
        path=BIND_PATH,
    )
    return url


async def _notify_admins_pending(s: AsyncSession, user: User) -> list[str]:
    outbox = []
    admins = (
        await s.scalars(select(User.email).where(User.is_superadmin, User.status == UserStatus.active))
    ).all()
    for a in admins:
        outbox.append(
            await send_email(
                s,
                a,
                f"Virelo: {user.email} is waiting for approval",
                f"{user.name or user.email} <{user.email}> signed up through single sign-on and is waiting "
                f"for approval.\n\nReview: {_base()}/admin/users\n",
            )
        )
    return outbox


# ---------------------------------------------------------------------------- public endpoints


@router.get("/sso/providers")
async def list_providers() -> list[dict]:
    """Enabled, fully configured providers, for the buttons on the sign-in page."""
    async with db_session() as s:
        rows = (
            await s.scalars(
                select(IdentityProvider)
                .where(IdentityProvider.enabled)
                .order_by(IdentityProvider.display_name)
            )
        ).all()
    return [
        {"slug": p.slug, "display_name": p.display_name, "kind": p.kind.value} for p in rows if is_usable(p)
    ]


@router.get("/sso/{slug}/start")
async def sso_start(slug: str, request: Request, next: str = "/") -> Response:
    await rate_limit(f"sso-start:{client_ip(request)}", 30, 600)
    next_path = safe_next(next)
    redirect = RedirectResponse("/", status_code=303)
    try:
        url = await _begin(request, redirect, slug, mode="login", user_id=None, next_path=next_path)
    except oidc.SSOError as e:
        log.warning("sso start failed for %s: %s", slug, e)
        code = "provider_unavailable" if e.code == "provider_unavailable" else "sso_failed"
        return login_redirect(code, next_path=next_path)
    redirect.headers["location"] = url
    return redirect


@router.get("/sso/{slug}/callback")
async def sso_callback(
    slug: str, request: Request, code: str = "", state: str = "", error: str = ""
) -> Response:
    ip = client_ip(request)
    await rate_limit(f"sso-callback:{ip}", 30, 600)
    bind = request.cookies.get(bind_cookie(state), "") if state else ""
    # Check the browser binding before consuming the state: a request without the cookie (someone else
    # who got hold of the callback URL) must not be able to burn the real browser's flow.
    if not _bound(await auth_state.peek("sso", state), bind):
        return _clear_bind_cookie(login_redirect("expired"), state)
    flow = await auth_state.take("sso", state)
    if flow is None or not _bound(flow, bind):  # used up by a concurrent request in the meantime
        return _clear_bind_cookie(login_redirect("expired"), state)
    link_mode = flow.get("mode") == "link"
    next_path = safe_next(flow.get("next"))

    def fail(code: str) -> Response:
        r = settings_redirect(error=code) if link_mode else login_redirect(code, next_path=next_path)
        return _clear_bind_cookie(r, state)

    if flow.get("slug") != slug:
        return fail("expired")
    if error:
        return fail("cancelled" if error == "access_denied" else "sso_failed")
    if not code or len(code) > 2048:
        return fail("sso_failed")

    async with db_session() as s:
        p = await s.get(IdentityProvider, uuid.UUID(flow["provider_id"]))
        if not p or not is_usable(p):
            return fail("provider_unavailable")
        cfg, prov = to_config(p), _Prov(id=p.id, slug=slug, display_name=p.display_name)
    try:
        async with oidc.http_client() as http:
            ext = await oidc.complete(
                cfg,
                http,
                code=code,
                redirect_uri=redirect_uri(slug),
                code_verifier=str(flow["verifier"]),
                nonce=str(flow["nonce"]),
            )
    except oidc.SSOError as e:
        log.warning("sso callback failed for %s: %s", slug, e)
        async with db_session() as s:
            await audit(s, "auth.sso_failed", actor=None, ip=ip, provider=slug, reason=e.code)
        return fail(_PUBLIC_CODES.get(e.code, "sso_failed"))

    ext.email = ext.email.strip().lower()  # account lookups compare lower(email)
    if not oidc.email_allowed(cfg, ext):
        async with db_session() as s:
            await audit(s, "auth.sso_refused", actor=None, ip=ip, provider=slug, reason="domain_not_allowed")
        return fail("domain_not_allowed")

    if link_mode:
        return _clear_bind_cookie(await _finish_link(request, flow, prov, ext), state)
    return _clear_bind_cookie(await _finish_login(request, prov, cfg, ext, next_path), state)


SSO_FRESH_S = 300


async def fresh_sso(session_id: str) -> str | None:
    """The provider this session signed in with, if that was less than SSO_FRESH_S seconds ago."""
    mark = await auth_state.peek("sso-fresh", session_id)
    if not mark:
        return None
    return str(mark.get("provider") or "") or None


@dataclass(frozen=True)
class _Prov:
    id: uuid.UUID
    slug: str
    display_name: str


def _identity(user_id: uuid.UUID, provider_id: uuid.UUID, ext: oidc.ExternalUser) -> UserIdentity:
    return UserIdentity(
        user_id=user_id,
        provider_id=provider_id,
        issuer=ext.issuer,
        subject=ext.subject,
        email=ext.email,
        email_verified=ext.email_verified,
        display_name=ext.name,
        last_login_at=datetime.now(UTC),
    )


async def _auto_link_refusal(
    s: AsyncSession, user: User, prov: _Prov, cfg: oidc.ProviderConfig
) -> str | None:
    """Why a verified address must not sign in to the existing account `user` (None: it may)."""
    if not cfg.match_by_email:
        return "match_by_email_off"
    if user.is_superadmin:
        # An administrator connects providers from Settings, never by an address another system vouches for.
        return "administrator"
    # A second, different identity at the same provider claiming this address is suspicious.
    if await s.scalar(
        select(func.count())
        .select_from(UserIdentity)
        .where(UserIdentity.user_id == user.id, UserIdentity.provider_id == prov.id)
    ):
        return "conflict"
    if user.email_verified_at is None and user.status != UserStatus.pending_verification:
        # In use (e.g. created or approved by an administrator) but its address was never confirmed:
        # neither side has proved more than the other, so the owner has to connect it from Settings.
        return "account_email_unconfirmed"
    return None


async def _evict_squatter(s: AsyncSession, user: User, now: datetime) -> None:
    """Whoever created this unconfirmed account never proved the address; the provider just did. Remove
    every way the creator could still get in: password, sessions, pending email links, API keys, the
    authenticator app, passkeys and other connected accounts."""
    user.password_hash = None
    user.totp_enabled = False
    user.totp_secret_enc = None
    await s.execute(delete(Session).where(Session.user_id == user.id))
    await s.execute(delete(EmailToken).where(EmailToken.user_id == user.id))
    await s.execute(
        update(ApiKey).where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None)).values(revoked_at=now)
    )
    await s.execute(delete(Passkey).where(Passkey.user_id == user.id))
    await s.execute(delete(UserIdentity).where(UserIdentity.user_id == user.id))


async def _linked_notice(s: AsyncSession, user: User, prov: _Prov, ext: oidc.ExternalUser) -> str:
    base = _base()
    return await send_email(
        s,
        user.email,
        f"Virelo: {prov.display_name} sign-in was connected to your account",
        f"Hello{(' ' + user.name) if user.name else ''},\n\n"
        f"A {prov.display_name} account with your email address ({ext.email}) was just connected to your "
        f"Virelo account at {base} and used to sign in.\n\n"
        "If this was you, there is nothing to do. If it wasn't, sign in, remove it under Settings → "
        f"Connected accounts ({base}/settings#connected-accounts), change your password and tell your "
        "administrator.\n",
    )


async def _finish_login(
    request: Request, prov: _Prov, cfg: oidc.ProviderConfig, ext: oidc.ExternalUser, next_path: str
) -> Response:
    ip = client_ip(request)
    now = datetime.now(UTC)
    outbox: list[str] = []
    response: Response = login_redirect(next_path=next_path)
    try:
        async with db_session() as s:
            uid = await s.scalar(select(func.app_identity_user(prov.id, ext.issuer, ext.subject)))
            if uid:
                user = await s.get(User, uid, with_for_update=True)
                await set_actor(s, uid)
                ident = await s.scalar(
                    select(UserIdentity).where(
                        UserIdentity.provider_id == prov.id,
                        UserIdentity.issuer == ext.issuer,
                        UserIdentity.subject == ext.subject,
                    )
                )
                if ident:
                    ident.last_login_at, ident.email, ident.email_verified = (
                        now,
                        ext.email,
                        ext.email_verified,
                    )
                    ident.display_name = ext.name
            else:
                if not ext.email or not ext.email_verified:
                    return login_redirect("idp_email_unverified", next_path=next_path)
                user = await s.scalar(
                    select(User).where(func.lower(User.email) == ext.email).with_for_update()
                )
                if user:
                    await set_actor(s, user.id)
                    reason = await _auto_link_refusal(s, user, prov, cfg)
                    if reason:
                        await audit(
                            s, "auth.sso_refused", actor=user.id, ip=ip, provider=prov.slug, reason=reason
                        )
                        code = "email_conflict" if reason == "conflict" else "account_exists"
                        return login_redirect(code, next_path=next_path)
                    if user.email_verified_at is None:  # still pending_verification (see above)
                        await _evict_squatter(s, user, now)
                        user.email_verified_at = now
                        if await signup_mode(s) == "open":
                            user.status = UserStatus.active
                        else:
                            user.status = UserStatus.pending_approval
                            outbox += await _notify_admins_pending(s, user)
                    s.add(_identity(user.id, prov.id, ext))
                    await audit(
                        s, "auth.identity_linked", actor=user.id, ip=ip, provider=prov.slug, automatic=True
                    )
                    outbox.append(await _linked_notice(s, user, prov, ext))
                else:
                    mode = await signup_mode(s)
                    if mode == "invite":
                        return login_redirect("invite_only", next_path=next_path)
                    user = User(
                        email=ext.email,
                        name=ext.name,
                        password_hash=None,
                        status=UserStatus.active if mode == "open" else UserStatus.pending_approval,
                        email_verified_at=now,
                        signup_note="",
                    )
                    s.add(user)
                    await s.flush()
                    await set_actor(s, user.id)
                    s.add(_identity(user.id, prov.id, ext))
                    await audit(
                        s,
                        "user.signup",
                        actor=user.id,
                        target_type="user",
                        target_id=user.id,
                        ip=ip,
                        sso=prov.slug,
                    )
                    if user.status == UserStatus.pending_approval:
                        outbox += await _notify_admins_pending(s, user)

            if not user:
                return login_redirect("sso_failed", next_path=next_path)
            if user.status in STATUS_MESSAGES:
                code, _ = STATUS_MESSAGES[user.status]
                response = login_redirect(code, next_path=next_path)
            else:
                sid = await create_session(s, response, request, user, mfa_verified=False)
                # A fresh sign-in at the provider confirms who this is for a few minutes, in place of a
                # password (accounts that only use single sign-on can then delete themselves).
                await auth_state.put("sso-fresh", sid, {"provider": prov.slug}, SSO_FRESH_S)
                mfa_pending = user.totp_enabled or await user_has_passkey(s, user.id)
                if not mfa_pending:
                    user.last_login_at = now
                    await ensure_personal_workspace(s, user)
                    await cancel_deletion_on_login(s, user.id, ip)  # signing in cancels a pending deletion
                await audit(
                    s,
                    "auth.login",
                    actor=user.id,
                    ip=ip,
                    method="sso",
                    provider=prov.slug,
                    mfa_pending=mfa_pending,
                )
    except IntegrityError:
        # A concurrent sign-in created the same account or identity first.
        log.info("sso sign-in for %s lost a race to a concurrent one", prov.slug)
        return login_redirect("email_conflict", next_path=next_path)
    await notify_after_commit(outbox)
    return response


async def _finish_link(request: Request, flow: dict, prov: _Prov, ext: oidc.ExternalUser) -> Response:
    p = await load_principal(request)
    if not p or not p.session or not p.mfa_ok or str(p.user.id) != flow.get("user_id"):
        return settings_redirect(error="not_signed_in")
    try:
        async with db_session(p.user.id) as s:
            owner = await s.scalar(select(func.app_identity_user(prov.id, ext.issuer, ext.subject)))
            if owner and owner != p.user.id:
                await audit(
                    s,
                    "auth.identity_link_refused",
                    actor=p.user.id,
                    ip=client_ip(request),
                    provider=prov.slug,
                )
                return settings_redirect(error="already_linked")
            if not owner:
                s.add(_identity(p.user.id, prov.id, ext))
                await audit(
                    s,
                    "auth.identity_linked",
                    actor=p.user.id,
                    target_type="user",
                    target_id=p.user.id,
                    ip=client_ip(request),
                    provider=prov.slug,
                )
    except IntegrityError:
        return settings_redirect(error="already_linked")
    return settings_redirect(linked=prov.slug)


# ---------------------------------------------------------------------------- connected accounts


@router.get("/identities")
async def list_identities(p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        rows = (
            await s.execute(
                select(UserIdentity, IdentityProvider)
                .outerjoin(IdentityProvider, IdentityProvider.id == UserIdentity.provider_id)
                .where(UserIdentity.user_id == p.user.id)
                .order_by(UserIdentity.created_at)
            )
        ).all()
    return [
        {
            "id": str(i.id),
            "provider": {"slug": pr.slug, "display_name": pr.display_name, "kind": pr.kind.value}
            if pr
            else None,
            "email": i.email,
            "display_name": i.display_name,
            "created_at": i.created_at.isoformat() if i.created_at else None,
            "last_login_at": i.last_login_at.isoformat() if i.last_login_at else None,
        }
        for i, pr in rows
    ]


class LinkIn(BaseModel):
    provider: str = Field(min_length=2, max_length=40)


@router.post("/identities/link")
async def link_identity(
    body: LinkIn, request: Request, response: Response, p: Principal = Depends(current_principal)
) -> dict:
    if p.via_api_key or not p.session:
        raise HTTPException(403, "Link accounts from the web app.")
    await rate_limit(f"sso-link:{p.user.id}", 20, 600)
    try:
        url = await _begin(
            request, response, body.provider, mode="link", user_id=p.user.id, next_path="/settings"
        )
    except oidc.SSOError as e:
        log.warning("link start failed for %s: %s", body.provider, e)
        if e.code == "provider_unavailable":
            raise HTTPException(404, "This sign-in provider is not available.") from e
        raise HTTPException(502, "The sign-in provider could not be reached. Try again later.") from e
    return {"url": url}


async def other_sign_in_methods(
    s: AsyncSession,
    user: User,
    *,
    except_identity: uuid.UUID | None = None,
    except_passkey: uuid.UUID | None = None,
) -> int:
    """How many ways to sign in remain besides the one being removed (password, identities, passkeys)."""
    n = 1 if user.password_hash else 0
    q = select(func.count()).select_from(UserIdentity).where(UserIdentity.user_id == user.id)
    if except_identity:
        q = q.where(UserIdentity.id != except_identity)
    n += await s.scalar(q) or 0
    q = select(func.count()).select_from(Passkey).where(Passkey.user_id == user.id)
    if except_passkey:
        q = q.where(Passkey.id != except_passkey)
    n += await s.scalar(q) or 0
    return n


@router.delete("/identities/{identity_id}", status_code=204)
async def unlink_identity(
    identity_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    if p.via_api_key:
        raise HTTPException(403, "Manage connected accounts from the web app.")
    async with db_session(p.user.id) as s:
        ident = await s.get(UserIdentity, identity_id)
        if not ident or ident.user_id != p.user.id:
            raise HTTPException(404, "Not found")
        user = await s.get(User, p.user.id)
        if not await other_sign_in_methods(s, user, except_identity=ident.id):
            raise HTTPException(
                400,
                "This is your only way to sign in. Set a password (use “Forgot password”) or add a passkey first.",
            )
        await s.delete(ident)
        await audit(
            s,
            "auth.identity_unlinked",
            actor=p.user.id,
            target_type="user_identity",
            target_id=identity_id,
            ip=client_ip(request),
        )
