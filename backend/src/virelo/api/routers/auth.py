# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign-up, email verification, login (+TOTP), logout, password reset and MFA enrolment."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field, StringConstraints
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from virelo.api.deps import (
    COOKIE,
    Principal,
    check_origin,
    client_ip,
    count_hit,
    current_principal,
    limit_reached,
    load_principal,
    lock_second_factors,
    rate_limit,
    too_many,
    user_has_passkey,
)
from virelo.collab.maintenance import cancel_deletion_on_login
from virelo.config import get_settings
from virelo.db import db_session, set_actor
from virelo.db.models import (
    ApiKey,
    EmailToken,
    Session,
    TokenPurpose,
    User,
    UserStatus,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from virelo.security import crypto, totp
from virelo.security.passwords import hash_password, needs_rehash, password_problem, verify_password
from virelo.security.tokens import new_api_key, new_token, token_hash
from virelo.services import auth_state
from virelo.services.audit import audit
from virelo.services.email import enqueue
from virelo.services.settings_store import get_setting
from virelo.temporal_client import start_email

log = logging.getLogger("virelo.auth")
router = APIRouter(prefix="/auth", tags=["auth"])

TOKEN_TTL = {
    TokenPurpose.verify_email: timedelta(hours=48),
    TokenPurpose.reset_password: timedelta(hours=1),
    TokenPurpose.setup_account: timedelta(days=7),
}


# ---------------------------------------------------------------------------- helpers


async def signup_mode(s) -> str:
    value, _ = await get_setting(s, "signup")
    return value.get("mode") or get_settings().signup_mode


async def issue_email_token(s, user: User, purpose: TokenPurpose) -> str:
    await s.execute(delete(EmailToken).where(EmailToken.user_id == user.id, EmailToken.purpose == purpose))
    token = new_token()
    s.add(
        EmailToken(
            id=token_hash(token),
            user_id=user.id,
            purpose=purpose,
            expires_at=datetime.now(UTC) + TOKEN_TTL[purpose],
        )
    )
    return token


async def _open_token(s, user: User, purpose: TokenPurpose) -> bool:
    """Whether the user has an unused, unexpired link of this kind."""
    return bool(
        await s.scalar(
            select(EmailToken.id).where(
                EmailToken.user_id == user.id,
                EmailToken.purpose == purpose,
                EmailToken.used_at.is_(None),
                EmailToken.expires_at > datetime.now(UTC),
            )
        )
    )


def link(path: str, token: str) -> str:
    return f"{get_settings().public_url.rstrip('/')}{path}?token={token}"


async def send_email(s, to: str, subject: str, body: str) -> str:
    oid = await enqueue(s, to, subject, body)
    return str(oid)


async def consume_token(s, token: str, purpose: TokenPurpose) -> User:
    row = await s.get(EmailToken, token_hash(token), with_for_update=True)
    if not row or row.purpose != purpose or row.used_at or row.expires_at < datetime.now(UTC):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is invalid or has expired.")
    row.used_at = datetime.now(UTC)
    user = await s.get(User, row.user_id)
    if not user:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is invalid or has expired.")
    return user


def personal_workspace_name(user: User) -> str:
    # Workspace names hold 200 characters; a long account name must not make every sign-in fail.
    who = (user.name or user.email.split("@")[0]).strip()[:186].rstrip()
    return f"{who}'s workspace"


async def ensure_personal_workspace(s, user: User) -> None:
    has = await s.scalar(
        select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.user_id == user.id)
    )
    if not has:
        ws = Workspace(name=personal_workspace_name(user), created_by=user.id)
        s.add(ws)
        await s.flush()
        s.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=WorkspaceRole.owner))


async def create_session(s, response: Response, request: Request, user: User, *, mfa_verified: bool) -> str:
    """Add a session and set its cookie. Returns the session id (the token's hash)."""
    token = new_token()
    st = get_settings()
    s.add(
        Session(
            id=token_hash(token),
            user_id=user.id,
            mfa_verified=mfa_verified,
            expires_at=datetime.now(UTC) + timedelta(days=st.session_days),
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent", "")[:400],
        )
    )
    response.set_cookie(
        COOKIE,
        token,
        max_age=st.session_days * 86400,
        httponly=True,
        secure=st.secure_cookies,
        samesite="lax",
        path="/",
    )
    return token_hash(token)


async def notify_after_commit(outbox_ids: list[str]) -> None:
    for oid in outbox_ids:
        try:
            await start_email(oid)
        except Exception:  # the outbox row remains; admins can resend
            log.warning("could not queue email %s; it stays in the outbox", oid, exc_info=True)


TOTP_USED_TTL_S = (2 * totp.WINDOW + 2) * totp.STEP_S


async def totp_ok(user: User, code: str) -> bool:
    """Check an authenticator-app code against the user's stored secret, once: a code that was already
    accepted can't be used again (someone who saw it, or a phishing proxy, can't replay it)."""
    if not user.totp_secret_enc:
        return False
    step = totp.matched_step(crypto.decrypt_str(user.totp_secret_enc, f"totp:{user.id}"), code)
    return step is not None and await auth_state.claim("totp-used", f"{user.id}:{step}", TOTP_USED_TTL_S)


def user_public(u: User) -> dict:
    return {
        "id": str(u.id),
        "email": u.email,
        "name": u.name,
        "status": u.status.value,
        "is_superadmin": u.is_superadmin,
        "totp_enabled": u.totp_enabled,
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


# ---------------------------------------------------------------------------- sign-up


# A display name: surrounding whitespace removed, and not empty once it is.
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class SignupIn(BaseModel):
    email: EmailStr
    password: str
    name: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=1000)


@router.post("/signup", status_code=201)
async def signup(body: SignupIn, request: Request) -> dict:
    check_origin(request)
    ip = client_ip(request)
    await rate_limit(f"signup:{ip}", 5, 3600)
    if problem := password_problem(body.password):
        raise HTTPException(400, problem)
    email = body.email.lower()
    # Hashed whether or not the address has an account, so the response time doesn't tell.
    password_hash = hash_password(body.password)
    outbox: list[str] = []
    async with db_session() as s:
        mode = await signup_mode(s)
        if mode == "invite":
            raise HTTPException(403, "Registration on this Virelo is by invitation only.")
        user = await s.scalar(select(User).where(func.lower(User.email) == email).with_for_update())
        if user is not None:
            # Same response as success: don't reveal which emails have accounts. An address that was never
            # confirmed and whose link has expired is signed up afresh (new password, new link); otherwise it
            # would stay blocked for good.
            if user.status != UserStatus.pending_verification or await _open_token(
                s, user, TokenPurpose.verify_email
            ):
                return {"status": "check_email"}
            user.password_hash = password_hash
            user.name, user.signup_note = body.name.strip(), body.note.strip()
        else:
            user = User(
                email=email,
                name=body.name.strip(),
                password_hash=password_hash,
                status=UserStatus.pending_verification,
                signup_note=body.note.strip(),
            )
            try:
                async with s.begin_nested():
                    s.add(user)
                    await s.flush()
            except IntegrityError:
                return {"status": "check_email"}  # the same address signed up at the same moment
        token = await issue_email_token(s, user, TokenPurpose.verify_email)
        outbox.append(
            await send_email(
                s,
                email,
                "Confirm your email for Virelo",
                f"Hello{(' ' + user.name) if user.name else ''},\n\nConfirm your email address to continue:\n\n"
                f"{link('/verify-email', token)}\n\nThe link is valid for 48 hours. If you did not sign up, ignore this email.\n",
            )
        )
        await audit(s, "user.signup", actor=user.id, target_type="user", target_id=user.id, ip=ip)
    await notify_after_commit(outbox)
    return {"status": "check_email"}


class TokenIn(BaseModel):
    token: str


@router.post("/verify-email")
async def verify_email(body: TokenIn, request: Request) -> dict:
    check_origin(request)
    await rate_limit(f"verify:{client_ip(request)}", 20, 3600)
    outbox: list[str] = []
    async with db_session() as s:
        user = await consume_token(s, body.token, TokenPurpose.verify_email)
        user.email_verified_at = datetime.now(UTC)
        if user.status == UserStatus.pending_verification:
            mode = await signup_mode(s)
            if mode == "open":
                user.status = UserStatus.active
            else:
                user.status = UserStatus.pending_approval
                admins = (
                    await s.scalars(
                        select(User.email).where(User.is_superadmin, User.status == UserStatus.active)
                    )
                ).all()
                for a in admins:
                    outbox.append(
                        await send_email(
                            s,
                            a,
                            f"Virelo: {user.email} is waiting for approval",
                            f"{user.name or user.email} <{user.email}> confirmed their email and is waiting for approval.\n"
                            + (f"\nTheir note: {user.signup_note}\n" if user.signup_note else "")
                            + f"\nReview: {get_settings().public_url.rstrip('/')}/admin/users\n",
                        )
                    )
        await audit(s, "user.email_verified", actor=user.id, target_type="user", target_id=user.id)
        result = user.status.value
    await notify_after_commit(outbox)
    return {"status": result}


# ---------------------------------------------------------------------------- login


class LoginIn(BaseModel):
    email: EmailStr
    password: str


STATUS_MESSAGES = {
    UserStatus.pending_verification: (
        "email_unverified",
        "Confirm your email address first: check your inbox.",
    ),
    UserStatus.pending_approval: (
        "pending_approval",
        "Your account is waiting for an administrator's approval.",
    ),
    UserStatus.suspended: ("suspended", "This account is suspended."),
    UserStatus.rejected: ("rejected", "This account request was not approved."),
}


LOGIN_WINDOW_S = 600
LOGIN_FAILURES_PER_NETWORK = 10  # per address and client IP
LOGIN_FAILURES_PER_ADDRESS = 50  # per address, from anywhere


def login_failure_keys(email: str, ip: str) -> list[tuple[str, int]]:
    return [
        (f"login-fail:{email}:{ip}", LOGIN_FAILURES_PER_NETWORK),
        (f"login-fail-email:{email}", LOGIN_FAILURES_PER_ADDRESS),
    ]


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response) -> dict:
    check_origin(request)
    ip = client_ip(request)
    email = body.email.lower()
    await rate_limit(f"login-ip:{ip}", 30, 600)
    # Failed attempts are counted per address and network (so someone elsewhere can't lock the owner out),
    # with a much higher ceiling per address against slow guessing spread over many networks.
    failures = login_failure_keys(email, ip)
    for key, limit in failures:
        if await limit_reached(key, limit, LOGIN_WINDOW_S):
            raise too_many()
    async with db_session() as s:
        user = await s.scalar(select(User).where(func.lower(User.email) == email))
        if not user or not verify_password(user.password_hash, body.password):
            for key, _ in failures:
                await count_hit(key, LOGIN_WINDOW_S)
            await audit(s, "auth.login_failed", actor=user.id if user else None, ip=ip, email=email)
            raise HTTPException(401, "Email or password is incorrect.")
        if user.status in STATUS_MESSAGES:
            code, msg = STATUS_MESSAGES[user.status]
            raise HTTPException(403, detail={"code": code, "message": msg})
        await set_actor(s, user.id)
        if needs_rehash(user.password_hash or ""):
            user.password_hash = hash_password(body.password)
        await create_session(s, response, request, user, mfa_verified=False)
        mfa_required = user.totp_enabled or await user_has_passkey(s, user.id)
        # Signing in cancels a pending account deletion, but only once fully authenticated (after MFA).
        deletion_cancelled = await cancel_deletion_on_login(s, user.id, ip) if not mfa_required else False
        if not mfa_required:
            user.last_login_at = datetime.now(UTC)
            await ensure_personal_workspace(s, user)
        await audit(s, "auth.login", actor=user.id, ip=ip, mfa_pending=mfa_required)
    return {"mfa_required": mfa_required, **({"deletion_cancelled": True} if deletion_cancelled else {})}


class CodeIn(BaseModel):
    code: str


@router.post("/login/mfa")
async def login_mfa(body: CodeIn, request: Request) -> dict:
    check_origin(request)
    p = await load_principal(request)
    if not p or not p.session:
        raise HTTPException(401, "Sign in first.")
    await rate_limit(f"mfa:{p.user.id}", 8, 600)
    async with db_session(p.user.id) as s:
        user = await s.get(User, p.user.id)
        sess = await s.get(Session, p.session.id)
        if not user.totp_enabled or not user.totp_secret_enc:
            if p.has_passkey:
                # The second factor for this account is a passkey, not a code.
                raise HTTPException(
                    400, detail={"code": "use_passkey", "message": "Confirm with your passkey instead."}
                )
            # Nothing to verify. The session is not marked verified: no factor was checked, and a session
            # flagged verified would survive the owner enrolling one later.
            return {"ok": True}
        if not await totp_ok(user, body.code):
            await audit(s, "auth.mfa_failed", actor=user.id, ip=client_ip(request))
            raise HTTPException(401, "That code is not valid.")
        sess.mfa_verified = True
        user.last_login_at = datetime.now(UTC)
        await ensure_personal_workspace(s, user)
        await audit(s, "auth.mfa_ok", actor=user.id, ip=client_ip(request))
        deletion_cancelled = await cancel_deletion_on_login(s, user.id, client_ip(request))
    return {"ok": True, **({"deletion_cancelled": True} if deletion_cancelled else {})}


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict:
    check_origin(request)
    token = request.cookies.get(COOKIE)
    if token:
        async with db_session() as s:
            await s.execute(delete(Session).where(Session.id == token_hash(token)))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
async def me(request: Request) -> dict:
    p = await load_principal(request)
    if not p:
        raise HTTPException(401, "Sign in required")
    rows = []
    if p.mfa_ok:  # a session still waiting for its second factor learns nothing about the workspaces
        async with db_session(p.user.id) as s:
            rows = (
                await s.execute(
                    select(Workspace.id, Workspace.name, WorkspaceMember.role)
                    .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                    .where(WorkspaceMember.user_id == p.user.id)
                    .order_by(Workspace.created_at)
                )
            ).all()
    return {
        "user": user_public(p.user),
        "mfa_verified": p.mfa_ok,
        "mfa_methods": [m for m, on in (("totp", p.user.totp_enabled), ("passkey", p.has_passkey)) if on],
        "has_password": bool(p.user.password_hash),
        "workspaces": [{"id": str(i), "name": n, "role": r.value} for i, n, r in rows],
    }


# ---------------------------------------------------------------------------- password reset


class ForgotIn(BaseModel):
    email: EmailStr


@router.post("/password/forgot")
async def forgot(body: ForgotIn, request: Request) -> dict:
    check_origin(request)
    await rate_limit(f"forgot:{client_ip(request)}", 5, 3600)
    outbox: list[str] = []
    async with db_session() as s:
        user = await s.scalar(select(User).where(func.lower(User.email) == body.email.lower()))
        if user and user.status not in (UserStatus.rejected,):
            token = await issue_email_token(s, user, TokenPurpose.reset_password)
            outbox.append(
                await send_email(
                    s,
                    user.email,
                    "Reset your Virelo password",
                    f"Someone asked to reset the password for {user.email}.\n\nChoose a new password:\n\n"
                    f"{link('/reset-password', token)}\n\nThe link is valid for 1 hour. If this wasn't you, ignore this email.\n",
                )
            )
            await audit(s, "auth.password_reset_requested", actor=user.id, ip=client_ip(request))
    await notify_after_commit(outbox)
    return {"status": "check_email"}


class ResetIn(BaseModel):
    token: str
    password: str


@router.post("/password/reset")
async def reset(body: ResetIn, request: Request) -> dict:
    check_origin(request)
    await rate_limit(f"reset:{client_ip(request)}", 10, 3600)
    if problem := password_problem(body.password):
        raise HTTPException(400, problem)
    async with db_session() as s:
        row = await s.get(EmailToken, token_hash(body.token))
        purpose = row.purpose if row else TokenPurpose.reset_password
        if purpose not in (TokenPurpose.reset_password, TokenPurpose.setup_account):
            raise HTTPException(400, "This link is invalid or has expired.")
        user = await consume_token(s, body.token, purpose)
        user.password_hash = hash_password(body.password)
        if not user.email_verified_at and user.status != UserStatus.pending_verification:
            # The link reached the address, which proves it belongs to this person (this also lets an
            # account an administrator approved before it was confirmed confirm it). Accounts still waiting
            # for their sign-up confirmation finish that through the verification link.
            user.email_verified_at = datetime.now(UTC)
        await s.execute(delete(Session).where(Session.user_id == user.id))
        # A reset is what people do when they think someone else got in: end every way in, keys included.
        revoked = (
            await s.execute(
                update(ApiKey)
                .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
                .values(revoked_at=func.now())
            )
        ).rowcount or 0
        await audit(
            s,
            "auth.password_set",
            actor=user.id,
            ip=client_ip(request),
            purpose=purpose.value,
            sessions_ended=True,
            api_keys_revoked=revoked,
        )
    return {"ok": True, "api_keys_revoked": revoked}


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str


@router.post("/password/change")
async def change_password(
    body: ChangePasswordIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    if p.via_api_key or p.session is None:
        raise HTTPException(403, "Change your password in the web app, not with an API key.")
    # Each attempt checks the current password: limited, so a stolen session can't be used to guess it.
    await rate_limit(f"pw-change:{p.user.id}", 10, 600)
    if problem := password_problem(body.new_password):
        raise HTTPException(400, problem)
    async with db_session() as s:
        user = await s.get(User, p.user.id)
        if not verify_password(user.password_hash, body.current_password):
            raise HTTPException(400, "Current password is incorrect.")
        user.password_hash = hash_password(body.new_password)
        await s.execute(delete(Session).where(Session.user_id == user.id, Session.id != p.session.id))
        # Keys made with the old password may be in someone else's hands too: revoke them all.
        revoked = (
            await s.execute(
                update(ApiKey)
                .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
                .values(revoked_at=func.now())
            )
        ).rowcount or 0
        await audit(
            s, "auth.password_changed", actor=user.id, ip=client_ip(request), api_keys_revoked=revoked
        )
    return {"ok": True, "api_keys_revoked": revoked}


# ---------------------------------------------------------------------------- MFA (TOTP)


async def _session_principal(request: Request) -> Principal:
    """Signed in with password; MFA may still be pending (needed to enrol)."""
    check_origin(request)
    p = await load_principal(request)
    if not p or not p.session:
        raise HTTPException(401, "Sign in required")
    if p.has_passkey and not p.session.mfa_verified:
        raise HTTPException(401, detail={"code": "mfa_required", "message": "Confirm with your passkey"})
    if p.user.totp_enabled and not p.session.mfa_verified:
        raise HTTPException(401, detail={"code": "mfa_required", "message": "Enter your MFA code"})
    return p


@router.post("/mfa/totp/setup")
async def totp_setup(p: Principal = Depends(_session_principal)) -> dict:
    if p.user.totp_enabled:
        raise HTTPException(400, "MFA is already enabled.")
    secret = totp.new_secret()
    async with db_session() as s:
        user = await s.get(User, p.user.id)
        user.totp_secret_enc = crypto.encrypt(secret, f"totp:{user.id}")
    return {"secret": secret, "otpauth_uri": totp.provisioning_uri(secret, p.user.email)}


@router.post("/mfa/totp/enable")
async def totp_enable(body: CodeIn, request: Request, p: Principal = Depends(_session_principal)) -> dict:
    await rate_limit(f"mfa-enable:{p.user.id}", 10, 600)
    async with db_session() as s:
        user = await s.get(User, p.user.id)
        if not user.totp_secret_enc:
            raise HTTPException(400, "Start MFA setup first.")
        if not await totp_ok(user, body.code):
            raise HTTPException(400, "That code is not valid. Check your authenticator app's time.")
        user.totp_enabled = True
        sess = await s.get(Session, p.session.id)
        sess.mfa_verified = True
        await s.execute(delete(Session).where(Session.user_id == user.id, Session.id != p.session.id))
        await audit(s, "auth.mfa_enabled", actor=user.id, ip=client_ip(request))
    return {"ok": True}


@router.post("/mfa/totp/disable")
async def totp_disable(body: CodeIn, request: Request, p: Principal = Depends(current_principal)) -> dict:
    if p.via_api_key:
        raise HTTPException(403, "Turn off two-factor authentication in the web app, not with an API key.")
    if p.user.is_superadmin and not p.has_passkey:
        raise HTTPException(400, "Administrators must keep MFA enabled. Add a passkey first.")
    await rate_limit(f"mfa-disable:{p.user.id}", 10, 600)  # no guessing the code from a stolen session
    async with db_session(p.user.id) as s:
        await lock_second_factors(s, p.user.id)
        user = await s.get(User, p.user.id)
        # Checked again under the lock: a passkey deleted at the same moment must not leave an
        # administrator without any second factor.
        if user.is_superadmin and not await user_has_passkey(s, user.id):
            raise HTTPException(400, "Administrators must keep MFA enabled. Add a passkey first.")
        if not user.totp_enabled or not await totp_ok(user, body.code):
            raise HTTPException(400, "That code is not valid.")
        user.totp_enabled = False
        user.totp_secret_enc = None
        await audit(s, "auth.mfa_disabled", actor=user.id, ip=client_ip(request))
    return {"ok": True}


@router.get("/sessions")
async def list_sessions(p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session() as s:
        rows = (
            await s.scalars(
                select(Session).where(Session.user_id == p.user.id).order_by(Session.last_seen_at.desc())
            )
        ).all()
    return [
        {
            "id": r.id[:12],
            "current": p.session is not None and r.id == p.session.id,
            "ip": r.ip,
            "user_agent": r.user_agent,
            "created_at": r.created_at.isoformat(),
            "last_seen_at": r.last_seen_at.isoformat(),
        }
        for r in rows
    ]


@router.post("/sessions/revoke-others")
async def revoke_others(request: Request, p: Principal = Depends(current_principal)) -> dict:
    async with db_session() as s:
        q = delete(Session).where(Session.user_id == p.user.id)
        if p.session:
            q = q.where(Session.id != p.session.id)
        ended = (await s.execute(q)).rowcount
        await audit(s, "auth.sessions_revoked", actor=p.user.id, ip=client_ip(request), sessions=ended)
    return {"ok": True}


# ---------------------------------------------------------------------------- API keys
# Keys act as the user who created them (same workspaces, same row-level security). Only the hash is stored;
# the key is shown once. Keys cannot create other keys.


class ApiKeyIn(BaseModel):
    name: Name
    # "api": the whole Virelo API (and the model gateway). "inference": only the model gateway (/v1 and
    # /anthropic), for IDEs and coding agents; such a key cannot read files, chats or settings.
    kind: Literal["api", "inference"] = "api"
    expires_in_days: int | None = Field(default=None, ge=1, le=730)
    # Gateway restrictions; empty lists mean "all models" / "all protocols".
    allowed_models: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{1,63}$")]] = Field(
        default_factory=list, max_length=50
    )
    allowed_protocols: list[
        Literal[
            "openai_chat",
            "openai_responses",
            "openai_completions",
            "anthropic",
            "embeddings",
            "rerank",
            "fim",
        ]
    ] = Field(default_factory=list, max_length=7)
    requests_per_minute: int | None = Field(default=None, ge=1, le=100_000)
    tokens_per_day: int | None = Field(default=None, ge=1, le=2_000_000_000)


def _key_out(k: ApiKey) -> dict:
    return {
        "id": str(k.id),
        "name": k.name,
        "prefix": k.prefix,
        "kind": k.kind,
        "created_at": k.created_at.isoformat() if k.created_at else None,
        "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
        "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
        "expires_at": k.expires_at.isoformat() if k.expires_at else None,
        "allowed_models": list(k.allowed_models or []),
        "allowed_protocols": list(k.allowed_protocols or []),
        "requests_per_minute": k.requests_per_minute,
        "tokens_per_day": k.tokens_per_day,
    }


@router.get("/api-keys")
async def list_api_keys(p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session() as s:
        rows = (
            await s.scalars(
                select(ApiKey).where(ApiKey.user_id == p.user.id).order_by(ApiKey.created_at.desc())
            )
        ).all()
        return [_key_out(k) for k in rows]


@router.get("/api-keys/options")
async def api_key_options(p: Principal = Depends(current_principal)) -> dict:
    """What a key can be limited to: the model gateway's aliases and protocols, and where the gateway is."""
    from virelo.db.models_gateway import ModelAlias
    from virelo.gateway.keys import PROTOCOLS

    async with db_session() as s:
        rows = (
            await s.scalars(
                select(ModelAlias)
                .where(ModelAlias.enabled.is_(True))
                .order_by(ModelAlias.sort, ModelAlias.alias)
            )
        ).all()
    base = get_settings().public_url.rstrip("/")
    return {
        "models": [{"alias": r.alias, "description": r.description, "upstream": r.upstream} for r in rows],
        "protocols": list(PROTOCOLS),
        "openai_base_url": f"{base}/v1",
        "anthropic_base_url": f"{base}/anthropic",
    }


@router.post("/api-keys", status_code=201)
async def create_api_key(body: ApiKeyIn, request: Request, p: Principal = Depends(current_principal)) -> dict:
    if p.via_api_key:
        raise HTTPException(403, "API keys cannot create API keys; sign in to the web app.")
    if p.user.is_superadmin and not (p.mfa_enrolled and p.session and p.session.mfa_verified):
        raise HTTPException(
            403,
            detail={
                "code": "mfa_setup_required",
                "message": "Administrators must set up two-factor authentication before creating API keys.",
            },
        )
    key, prefix, digest = new_api_key()
    async with db_session() as s:
        active = await s.scalar(
            select(func.count())
            .select_from(ApiKey)
            .where(ApiKey.user_id == p.user.id, ApiKey.revoked_at.is_(None))
        )
        if active >= 25:
            raise HTTPException(409, "You have 25 active keys; revoke one first.")
        if body.allowed_models:
            from virelo.db.models_gateway import ModelAlias

            known = set(
                (
                    await s.scalars(select(ModelAlias.alias).where(ModelAlias.alias.in_(body.allowed_models)))
                ).all()
            )
            unknown = sorted(set(body.allowed_models) - known)
            if unknown:
                raise HTTPException(422, f"No such model alias: {', '.join(unknown)}")
        k = ApiKey(
            user_id=p.user.id,
            name=body.name,
            prefix=prefix,
            key_hash=digest,
            scopes=[],
            kind=body.kind,
            expires_at=datetime.now(UTC) + timedelta(days=body.expires_in_days)
            if body.expires_in_days
            else None,
            allowed_models=sorted(set(body.allowed_models)),
            allowed_protocols=sorted(set(body.allowed_protocols)),
            requests_per_minute=body.requests_per_minute,
            tokens_per_day=body.tokens_per_day,
        )
        s.add(k)
        await s.flush()
        await s.refresh(k)
        await audit(
            s,
            "auth.api_key_create",
            actor=p.user.id,
            target_type="api_key",
            target_id=k.id,
            ip=client_ip(request),
            kind=k.kind,
            expires_at=k.expires_at.isoformat() if k.expires_at else None,
        )
        return {**_key_out(k), "key": key}


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_api_key(
    key_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session() as s:
        k = await s.get(ApiKey, key_id)
        if not k or k.user_id != p.user.id:
            raise HTTPException(404, "Not found")
        # A key may revoke itself, but not the owner's other keys.
        if p.via_api_key and p.api_key_id != k.id:
            raise HTTPException(403, "An API key can only revoke itself; sign in to the web app.")
        if k.revoked_at is None:
            k.revoked_at = datetime.now(UTC)
            await audit(
                s,
                "auth.api_key_revoke",
                actor=p.user.id,
                target_type="api_key",
                target_id=k.id,
                ip=client_ip(request),
            )


# used by the CLI and admin router
__all__ = [
    "ensure_personal_workspace",
    "issue_email_token",
    "link",
    "notify_after_commit",
    "router",
    "send_email",
    "user_public",
    "uuid",
]
