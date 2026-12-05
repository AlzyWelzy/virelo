# SPDX-License-Identifier: AGPL-3.0-or-later
"""Passkeys: register, rename and delete them in Settings; sign in without a password; or use one as the
second factor after a password or single sign-on.

Every ceremony is two requests: `.../options` returns WebAuthn options and stores the challenge in
Valkey (single use, 5 minutes); `.../verify` checks the browser's response against it. Registration
and MFA challenges are tied to the session that asked for them; passwordless sign-in challenges to a
random flow id returned with the options.
"""

from __future__ import annotations

import base64
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from virelo.api.deps import (
    Principal,
    check_origin,
    client_ip,
    current_principal,
    load_principal,
    lock_second_factors,
    rate_limit,
)
from virelo.api.routers.auth import STATUS_MESSAGES, create_session, ensure_personal_workspace
from virelo.api.routers.sso import other_sign_in_methods
from virelo.collab.maintenance import cancel_deletion_on_login
from virelo.db import db_session, set_actor
from virelo.db.models import Session, User
from virelo.db.models_auth import Passkey
from virelo.security import passkeys as wa
from virelo.security.tokens import new_token
from virelo.services import auth_state
from virelo.services.audit import audit

log = logging.getLogger("virelo.passkeys")
router = APIRouter(prefix="/auth/passkeys", tags=["passkeys"])

CHALLENGE_TTL_S = 300
MAX_PASSKEYS = 20
_ALREADY_REGISTERED = "This passkey is already registered."


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s.encode())


def _out(k: Passkey) -> dict:
    return {
        "id": str(k.id),
        "name": k.name,
        "backed_up": k.backed_up,
        "transports": k.transports or [],
        "created_at": k.created_at.isoformat() if k.created_at else None,
        "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
    }


def _stored(rows: list[Passkey]) -> list[wa.StoredCredential]:
    return [
        wa.StoredCredential(credential_id=k.credential_id, transports=list(k.transports or [])) for k in rows
    ]


async def _session_principal(request: Request, *, mfa_pending_ok: bool) -> Principal:
    """A browser session (never an API key). `mfa_pending_ok` allows a session still waiting for MFA."""
    check_origin(request)
    p = await load_principal(request)
    if not p or not p.session:
        raise HTTPException(401, "Sign in required")
    if not mfa_pending_ok and not p.mfa_ok:
        raise HTTPException(401, detail={"code": "mfa_required", "message": "Complete two-factor sign-in"})
    return p


def _rejected(e: Exception) -> HTTPException:
    log.info("passkey ceremony rejected: %s", e)
    return HTTPException(400, "The passkey response could not be verified. Try again.")


# ---------------------------------------------------------------------------- manage


@router.get("")
async def list_passkeys(p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        rows = (
            await s.scalars(select(Passkey).where(Passkey.user_id == p.user.id).order_by(Passkey.created_at))
        ).all()
    return [_out(k) for k in rows]


@router.post("/register/options")
async def register_options(request: Request) -> dict:
    p = await _session_principal(request, mfa_pending_ok=False)
    await rate_limit(f"passkey-reg:{p.user.id}", 20, 600)
    async with db_session(p.user.id) as s:
        rows = list((await s.scalars(select(Passkey).where(Passkey.user_id == p.user.id))).all())
    if len(rows) >= MAX_PASSKEYS:
        raise HTTPException(409, f"You have {MAX_PASSKEYS} passkeys; delete one first.")
    options, challenge = wa.registration_options(
        wa.relying_party(),
        user_id=p.user.id,
        email=p.user.email,
        display_name=p.user.name,
        existing=_stored(rows),
    )
    await auth_state.put("passkey-reg", p.session.id, {"challenge": _b64(challenge)}, CHALLENGE_TTL_S)
    return {"options": options}


class RegisterIn(BaseModel):
    credential: dict[str, Any]
    name: str = Field(default="", max_length=100)


@router.post("/register/verify", status_code=201)
async def register_verify(body: RegisterIn, request: Request) -> dict:
    p = await _session_principal(request, mfa_pending_ok=False)
    flow = await auth_state.take("passkey-reg", p.session.id)
    if not flow:
        raise HTTPException(400, "The passkey request expired. Start again.")
    try:
        cred = wa.verify_registration(wa.relying_party(), body.credential, _unb64(flow["challenge"]))
    except wa.PasskeyError as e:
        raise _rejected(e) from e
    async with db_session(p.user.id) as s:
        if await s.scalar(select(Passkey.id).where(Passkey.credential_id == cred.credential_id)):
            raise HTTPException(409, _ALREADY_REGISTERED)
        count = await s.scalar(select(func.count()).select_from(Passkey).where(Passkey.user_id == p.user.id))
        if count >= MAX_PASSKEYS:
            raise HTTPException(409, f"You have {MAX_PASSKEYS} passkeys; delete one first.")
        user = await s.get(User, p.user.id, with_for_update=True)
        first_factor = not user.totp_enabled and not count
        k = Passkey(
            user_id=p.user.id,
            credential_id=cred.credential_id,
            public_key=cred.public_key,
            sign_count=cred.sign_count,
            name=body.name.strip() or f"Passkey {count + 1}",
            aaguid=cred.aaguid,
            transports=cred.transports,
            backed_up=cred.backed_up,
        )
        s.add(k)
        try:
            await s.flush()
        except IntegrityError as e:
            # Registered to another account (invisible here under row-level security) or concurrently.
            raise HTTPException(409, _ALREADY_REGISTERED) from e
        await s.refresh(k)
        # The passkey is now an enrolled second factor; this session just proved possession of it.
        sess = await s.get(Session, p.session.id)
        if sess:
            sess.mfa_verified = True
        if first_factor:
            # Until now any session of this account counted as fully signed in. Sign the others out, as
            # turning on the authenticator app does, so one opened with only the password can't stay.
            await s.execute(delete(Session).where(Session.user_id == p.user.id, Session.id != p.session.id))
        await audit(
            s,
            "auth.passkey_added",
            actor=p.user.id,
            target_type="passkey",
            target_id=k.id,
            ip=client_ip(request),
            other_sessions_ended=first_factor,
        )
        return _out(k)


class RenameIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


@router.patch("/{passkey_id}")
async def rename_passkey(
    passkey_id: uuid.UUID, body: RenameIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        k = await s.get(Passkey, passkey_id)
        if not k or k.user_id != p.user.id:
            raise HTTPException(404, "Not found")
        k.name = body.name
        return _out(k)


@router.delete("/{passkey_id}", status_code=204)
async def delete_passkey(
    passkey_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    if p.via_api_key:
        raise HTTPException(403, "Manage passkeys from the web app.")
    async with db_session(p.user.id) as s:
        await lock_second_factors(s, p.user.id)  # see totp_disable: the two must not race
        k = await s.get(Passkey, passkey_id)
        if not k or k.user_id != p.user.id:
            raise HTTPException(404, "Not found")
        user = await s.get(User, p.user.id)
        others = await s.scalar(
            select(func.count()).select_from(Passkey).where(Passkey.user_id == user.id, Passkey.id != k.id)
        )
        if user.is_superadmin and not user.totp_enabled and not others:
            raise HTTPException(
                400, "Administrators must keep two-factor authentication. Set up an authenticator app first."
            )
        if not await other_sign_in_methods(s, user, except_passkey=k.id):
            raise HTTPException(400, "This is your only way to sign in. Set a password first.")
        await s.delete(k)
        await audit(
            s,
            "auth.passkey_removed",
            actor=p.user.id,
            target_type="passkey",
            target_id=passkey_id,
            ip=client_ip(request),
        )


# ---------------------------------------------------------------------------- passwordless sign-in


@router.post("/login/options")
async def login_options(request: Request) -> dict:
    check_origin(request)
    await rate_limit(f"passkey-login:{client_ip(request)}", 30, 600)
    options, challenge = wa.authentication_options(wa.relying_party())
    flow_id = new_token()
    await auth_state.put("passkey-login", flow_id, {"challenge": _b64(challenge)}, CHALLENGE_TTL_S)
    return {"flow_id": flow_id, "options": options}


class LoginIn(BaseModel):
    flow_id: str = Field(min_length=10, max_length=200)
    credential: dict[str, Any]


_NOT_RECOGNISED = "This passkey isn't registered on this Virelo, or it was removed."


@router.post("/login/verify")
async def login_verify(body: LoginIn, request: Request, response: Response) -> dict:
    check_origin(request)
    ip = client_ip(request)
    await rate_limit(f"passkey-login:{ip}", 30, 600)
    flow = await auth_state.take("passkey-login", body.flow_id)
    cancelled = False
    if not flow:
        raise HTTPException(400, "The sign-in request expired. Try again.")
    try:
        assertion = wa.parse_assertion(body.credential)
    except wa.PasskeyError as e:
        raise _rejected(e) from e
    user_id = wa.user_id_from_handle(assertion.user_handle)
    if not user_id:
        raise HTTPException(401, _NOT_RECOGNISED)
    rp = wa.relying_party()
    async with db_session() as s:
        user = await s.get(User, user_id)
        if not user:
            raise HTTPException(401, _NOT_RECOGNISED)
        await set_actor(s, user.id)
        k = await s.scalar(
            select(Passkey)
            .where(Passkey.user_id == user.id, Passkey.credential_id == assertion.credential_id)
            .with_for_update()
        )
        if not k:
            raise HTTPException(401, _NOT_RECOGNISED)
        failure: wa.PasskeyError | None = None
        try:
            k.sign_count = wa.verify_assertion(
                rp,
                body.credential,
                _unb64(flow["challenge"]),
                public_key=k.public_key,
                sign_count=k.sign_count,
            )
        except wa.PasskeyError as e:
            failure = e
            await audit(s, "auth.login_failed", actor=user.id, ip=ip, method="passkey")
        if failure is None:
            k.last_used_at = datetime.now(UTC)
            if user.status in STATUS_MESSAGES:
                code, msg = STATUS_MESSAGES[user.status]
                raise HTTPException(403, detail={"code": code, "message": msg})
            # User verification is required, so the passkey alone is multi-factor.
            await create_session(s, response, request, user, mfa_verified=True)
            user.last_login_at = datetime.now(UTC)
            await ensure_personal_workspace(s, user)
            cancelled = await cancel_deletion_on_login(
                s, user.id, ip
            )  # signing in cancels a pending deletion
            await audit(s, "auth.login", actor=user.id, ip=ip, method="passkey", passkey=str(k.id))
    if failure is not None:
        raise _rejected(failure)
    return {"mfa_required": False, **({"deletion_cancelled": True} if cancelled else {})}


# ---------------------------------------------------------------------------- second factor


@router.post("/mfa/options")
async def mfa_options(request: Request) -> dict:
    p = await _session_principal(request, mfa_pending_ok=True)
    await rate_limit(f"mfa:{p.user.id}", 8, 600)
    async with db_session(p.user.id) as s:
        rows = list((await s.scalars(select(Passkey).where(Passkey.user_id == p.user.id))).all())
    if not rows:
        raise HTTPException(400, "You have no passkeys. Use your authenticator app code.")
    options, challenge = wa.authentication_options(wa.relying_party(), allow=_stored(rows))
    await auth_state.put("passkey-mfa", p.session.id, {"challenge": _b64(challenge)}, CHALLENGE_TTL_S)
    return {"options": options}


class MfaIn(BaseModel):
    credential: dict[str, Any]


async def check_own_assertion(
    s, user_id: uuid.UUID, credential: dict[str, Any], challenge: bytes
) -> tuple[Passkey, wa.PasskeyError | None]:
    """Verify an assertion by one of `user_id`'s passkeys against `challenge` (inside a transaction whose
    RLS user is `user_id`). Returns the passkey and the failure, if any; on success its signature counter
    and last use are updated. 400 for an unreadable response, 401 for a passkey that isn't theirs."""
    try:
        assertion = wa.parse_assertion(credential)
    except wa.PasskeyError as e:
        raise _rejected(e) from e
    k = await s.scalar(
        select(Passkey)
        .where(Passkey.user_id == user_id, Passkey.credential_id == assertion.credential_id)
        .with_for_update()
    )
    if not k:
        raise HTTPException(401, _NOT_RECOGNISED)
    try:
        k.sign_count = wa.verify_assertion(
            wa.relying_party(), credential, challenge, public_key=k.public_key, sign_count=k.sign_count
        )
    except wa.PasskeyError as e:
        return k, e
    k.last_used_at = datetime.now(UTC)
    return k, None


@router.post("/mfa/verify")
async def mfa_verify(body: MfaIn, request: Request) -> dict:
    p = await _session_principal(request, mfa_pending_ok=True)
    ip = client_ip(request)
    flow = await auth_state.take("passkey-mfa", p.session.id)
    cancelled = False
    if not flow:
        raise HTTPException(400, "The request expired. Try again.")
    async with db_session(p.user.id) as s:
        _, failure = await check_own_assertion(s, p.user.id, body.credential, _unb64(flow["challenge"]))
        if failure is not None:
            await audit(s, "auth.mfa_failed", actor=p.user.id, ip=ip, method="passkey")
        if failure is None:
            sess = await s.get(Session, p.session.id)
            sess.mfa_verified = True
            user = await s.get(User, p.user.id)
            user.last_login_at = datetime.now(UTC)
            await ensure_personal_workspace(s, user)
            cancelled = await cancel_deletion_on_login(s, user.id, ip)
            await audit(s, "auth.mfa_ok", actor=p.user.id, ip=ip, method="passkey")
    if failure is not None:
        raise _rejected(failure)
    return {"ok": True, **({"deletion_cancelled": True} if cancelled else {})}


# ---------------------------------------------------------------------------- re-authentication


@router.post("/reauth/options")
async def reauth_options(request: Request) -> dict:
    """A challenge to confirm a sensitive action (deleting the account) with a passkey instead of the
    password. Fully signed-in browser sessions only; the answer goes to that action, which checks it with
    `check_reauth`."""
    p = await _session_principal(request, mfa_pending_ok=False)
    await rate_limit(f"passkey-reauth:{p.user.id}", 10, 600)
    async with db_session(p.user.id) as s:
        rows = list((await s.scalars(select(Passkey).where(Passkey.user_id == p.user.id))).all())
    if not rows:
        raise HTTPException(400, "You have no passkeys.")
    options, challenge = wa.authentication_options(wa.relying_party(), allow=_stored(rows))
    await auth_state.put("passkey-reauth", p.session.id, {"challenge": _b64(challenge)}, CHALLENGE_TTL_S)
    return {"options": options}


async def check_reauth(s, p: Principal, credential: dict[str, Any]) -> bool:
    """Whether `credential` answers this session's re-authentication challenge with one of the user's
    passkeys (single use: the challenge is consumed either way). User verification is required, so a
    passkey stands for both the password and the second factor."""
    flow = await auth_state.take("passkey-reauth", p.session.id) if p.session else None
    if not flow:
        return False
    try:
        _, failure = await check_own_assertion(s, p.user.id, credential, _unb64(flow["challenge"]))
    except HTTPException:
        return False
    return failure is None
