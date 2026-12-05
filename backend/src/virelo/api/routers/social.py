# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social media: accounts, composer, scheduling, approvals, kill switch, analytics.

Roles: members of a workspace can read its accounts and posts; owners, admins and members compose and schedule;
owners and admins connect accounts, set publishing policies, approve posts and pause publishing. Viewers are
read-only. Everything is also enforced by row-level security; resources in other workspaces return 404.

Platform tokens never leave the server: they are stored encrypted, readable only by the system, and no endpoint
returns them. Publishing happens in the worker (Temporal), never inside a request.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from virelo import social as _social  # noqa: F401  (registers event and notification types)
from virelo.api.deps import Principal, client_ip, current_principal, load_principal, rate_limit, valkey
from virelo.api.routers.workspaces import MANAGERS, WRITERS, my_role
from virelo.collab import notifications
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Asset, User, WorkspaceRole
from virelo.db.models_social import (
    SocialAccount,
    SocialCredential,
    SocialPost,
    SocialPostTarget,
    SocialSettings,
)
from virelo.jobs.service import create_job, job_out
from virelo.security.tokens import new_token, token_hash
from virelo.services import auth_state, storage
from virelo.services.audit import audit
from virelo.social import config, links, platforms, service
from virelo.social import http as social_http
from virelo.social.activities import decrypt_creds, encrypt_creds
from virelo.social.platforms.base import Connected, PlatformError, pkce_pair
from virelo.social.platforms.bluesky import APP_PASSWORD_RE, DEFAULT_PDS
from virelo.social.text import clean_hashtags

router = APIRouter(tags=["social"])
log = logging.getLogger("virelo.api.social")

FLOW_TTL_S = 600
BIND_COOKIE_PREFIX = "virelo_social_"
BIND_PATH = "/api/social/oauth"
PlatformKey = Literal["mastodon", "bluesky", "linkedin", "x", "facebook", "instagram", "youtube", "tiktok"]


# ---------------------------------------------------------------------------- helpers


async def _member(s, ws_id: uuid.UUID, p: Principal) -> WorkspaceRole:
    return await my_role(s, ws_id, p.user.id)


async def _writer(s, ws_id: uuid.UUID, p: Principal) -> WorkspaceRole:
    role = await my_role(s, ws_id, p.user.id)
    if role not in WRITERS:
        raise HTTPException(403, "Viewers can't change social posts.")
    return role


async def _manager(s, ws_id: uuid.UUID, p: Principal, what: str = "do this") -> WorkspaceRole:
    role = await my_role(s, ws_id, p.user.id)
    if role not in MANAGERS:
        raise HTTPException(403, f"Only workspace owners and admins can {what}.")
    return role


async def _post(s, post_id: uuid.UUID) -> SocialPost:
    post = await s.get(SocialPost, post_id)
    if post is None:
        raise HTTPException(404, "Post not found")
    return post


async def _lock(s, post: SocialPost) -> SocialPost:
    """Lock the row after the role check. Row-level security does not let people lock a post that is being
    published (only the system changes those), which is reported as such."""
    row = await s.scalar(
        select(SocialPost)
        .where(SocialPost.id == post.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(409, "This post is being published right now.")
    return row


async def _account(s, account_id: uuid.UUID) -> SocialAccount:
    a = await s.get(SocialAccount, account_id)
    if a is None:
        raise HTTPException(404, "Account not found")
    return a


def _aware(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    try:
        # In UTC: a time at the very edge of the calendar (9999-12-31T23:00-05:00) can't be stored.
        return d.astimezone(UTC) if d.tzinfo else d.replace(tzinfo=UTC)
    except (OverflowError, ValueError):
        raise HTTPException(422, "That date is out of range.") from None


async def _full_post(s, post: SocialPost) -> dict[str, Any]:
    targets = await service.targets_of(s, post.id)
    out = service.post_out(post, targets)
    try:
        out["checks"] = await service.full_check(s, post, targets)
    except HTTPException as e:  # a file was deleted since the post was written
        out["checks"] = [{"account_id": None, "problems": [str(e.detail)]}]
    return out


# ---------------------------------------------------------------------------- platforms


@router.get("/social/platforms")
async def list_platforms(p: Principal = Depends(current_principal)) -> list[dict]:
    """Every platform, whether the administrator has made it available, and what it supports."""
    async with db_session(p.user.id) as s:
        states = {k: await config.platform_state(s, k) for k in platforms.PLATFORMS}
    out = []
    for k, pl in platforms.PLATFORMS.items():
        c = pl.caps
        out.append(
            {
                "key": k,
                "label": pl.label,
                "auth": pl.auth,
                "available": states[k].usable,
                "needs_admin_app": pl.needs_admin_app,
                "char_limit": c.char_limit,
                "max_images": c.max_images,
                "max_videos": c.max_videos,
                "requires_media": c.requires_media,
                "link_card": c.link_card,
                "metrics": c.metrics,
                "notes": pl.notes,
                "policy_choices": {k2: list(v) for k2, v in service.POLICY_CHOICES.get(k, {}).items()},
            }
        )
    return out


# ---------------------------------------------------------------------------- accounts


@router.get("/workspaces/{ws_id}/social/accounts")
async def list_accounts(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _member(s, ws_id, p)
        rows = (
            await s.scalars(
                select(SocialAccount)
                .where(SocialAccount.workspace_id == ws_id)
                .order_by(SocialAccount.platform, SocialAccount.handle)
            )
        ).all()
        return [service.account_out(a) for a in rows]


class ConnectIn(BaseModel):
    platform: PlatformKey
    instance_url: str = Field(default="", max_length=300)
    # Bluesky
    handle: str = Field(default="", max_length=300)
    app_password: str = Field(default="", max_length=200)
    # Mastodon: a token created in the server's Development settings, instead of the OAuth redirect
    access_token: str = Field(default="", max_length=500)


def bind_cookie(state: str) -> str:
    return BIND_COOKIE_PREFIX + token_hash(state)[:16]


async def _store_accounts(
    p: Principal, ws_id: uuid.UUID, platform: str, instance: str, connected: list[Connected], ip: str
) -> list[dict]:
    """Insert or update the accounts (person's session: row-level security checks the role), then their
    encrypted credentials (system session: users never read or write credentials directly)."""
    keep = [c for c in connected if (c.profile.platform or platform) == platform and c.profile.external_id]
    if not keep:
        raise HTTPException(400, "No account of that kind was found to connect.")
    saved: list[tuple[uuid.UUID, Connected]] = []
    out: list[dict] = []
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p, "connect social accounts")
        for c in keep:
            a = await s.scalar(
                select(SocialAccount).where(
                    SocialAccount.workspace_id == ws_id,
                    SocialAccount.platform == platform,
                    SocialAccount.instance_url == instance,
                    SocialAccount.external_id == c.profile.external_id,
                )
            )
            if a is None:
                a = SocialAccount(
                    id=uuid.uuid4(),
                    workspace_id=ws_id,
                    platform=platform,
                    instance_url=instance,
                    external_id=c.profile.external_id,
                    policy=service.default_policy(platform),
                    created_by=p.user.id,
                )
                s.add(a)
            a.handle = c.profile.handle[:300]
            a.display_name = c.profile.display_name[:300]
            a.avatar_url = c.profile.avatar_url[:2000]
            a.profile_url = c.profile.profile_url[:2000]
            a.meta = c.profile.meta
            a.status, a.last_error, a.updated_at = "active", "", func.now()
            await s.flush()
            saved.append((a.id, c))
            await audit(
                s,
                "social.account_connect",
                actor=p.user.id,
                target_type="social_account",
                target_id=a.id,
                workspace_id=ws_id,
                ip=ip,
                platform=platform,
                handle=a.handle,
            )
            await s.refresh(a)
            out.append(service.account_out(a))
    async with db_session(is_admin=True) as s:
        for aid, c in saved:
            row = await s.get(SocialCredential, aid, with_for_update=True)
            if row is None:
                row = SocialCredential(account_id=aid, workspace_id=ws_id, secret_enc=b"")
                s.add(row)
            row.secret_enc = encrypt_creds(aid, c.creds)
            row.expires_at, row.refreshed_at, row.updated_at = c.expires_at, func.now(), func.now()
    return out


@router.post("/workspaces/{ws_id}/social/accounts/connect")
async def connect_account(
    ws_id: uuid.UUID,
    body: ConnectIn,
    request: Request,
    response: Response,
    p: Principal = Depends(current_principal),
) -> dict:
    """Bluesky (app password) and Mastodon tokens connect directly and return `accounts`. OAuth platforms return
    `authorize_url`: send the browser there; it comes back to /api/social/oauth/callback."""
    await rate_limit(f"social-connect:{p.user.id}", 20, 600)
    pl = platforms.PLATFORMS[body.platform]
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p, "connect social accounts")
        state = await config.platform_state(s, body.platform)
        hosts = await config.private_hosts(s)
        app = await config.app_config(s, body.platform) if pl.needs_admin_app else None
    if not state.usable:
        raise HTTPException(
            409,
            f"{pl.label} is not available on this installation. An administrator can set it up in the admin console.",
        )
    ip = client_ip(request)
    redirect = config.redirect_uri()

    if body.platform == "bluesky":
        if not body.handle.strip() or not body.app_password.strip():
            raise HTTPException(422, "Enter your Bluesky handle and an app password.")
        if not APP_PASSWORD_RE.match(body.app_password.strip()):
            raise HTTPException(
                422,
                "Use an app password (xxxx-xxxx-xxxx-xxxx) from Bluesky's settings, never your main password.",
            )
        try:
            pds = await social_http.check_instance_url(body.instance_url or DEFAULT_PDS, hosts)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        try:
            async with social_http.client(hosts) as http:
                c = await platforms.PLATFORMS["bluesky"].create_session(  # type: ignore[attr-defined]
                    http, pds, body.handle.strip().lstrip("@"), body.app_password.strip()
                )
        except PlatformError as e:
            raise HTTPException(400, e.message) from e
        return {"accounts": await _store_accounts(p, ws_id, "bluesky", pds, [c], ip)}

    if body.platform == "mastodon":
        try:
            instance = await social_http.check_instance_url(body.instance_url, hosts)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        masto = platforms.PLATFORMS["mastodon"]
        try:
            async with social_http.client(hosts) as http:
                if body.access_token.strip():
                    c = await masto.connect_token(http, instance, body.access_token.strip())  # type: ignore[attr-defined]
                    return {"accounts": await _store_accounts(p, ws_id, "mastodon", instance, [c], ip)}
                async with db_session(is_admin=True) as s:
                    app = await config.mastodon_app(s, instance, redirect)
                if app is None:
                    app = await masto.register_app(http, instance, redirect, get_settings().public_url)  # type: ignore[attr-defined]
                    async with db_session(is_admin=True) as s:
                        await config.save_mastodon_app(s, instance, redirect, app)
        except PlatformError as e:
            raise HTTPException(400, e.message) from e
    else:
        instance = ""
        if app is None:
            raise HTTPException(409, f"{pl.label} is not configured by the administrator.")

    st, bind = new_token(), new_token()
    verifier, challenge = pkce_pair()
    await auth_state.put(
        "social",
        st,
        {
            "ws": str(ws_id),
            "user": str(p.user.id),
            "platform": body.platform,
            "instance": instance,
            "verifier": verifier,
            "bind": token_hash(bind),
        },
        FLOW_TTL_S,
    )
    response.set_cookie(
        bind_cookie(st),
        bind,
        max_age=FLOW_TTL_S,
        httponly=True,
        secure=get_settings().secure_cookies,
        samesite="lax",
        path=BIND_PATH,
    )
    url = pl.authorize_url(app, redirect_uri=redirect, state=st, code_challenge=challenge, instance=instance)  # type: ignore[arg-type]
    return {"authorize_url": url}


def _back(ws: str | None, **params: str) -> RedirectResponse:
    base = get_settings().public_url.rstrip("/")
    path = f"/w/{ws}/social" if ws else "/"
    return RedirectResponse(f"{base}{path}?{urlencode({'tab': 'accounts', **params})}", status_code=303)


@router.get("/social/oauth/callback")
async def oauth_callback(request: Request, code: str = "", state: str = "", error: str = "") -> Response:
    """Where platforms send the browser back. Bound to the browser that started the flow and to the signed-in
    person who started it; codes and tokens are never reflected."""
    await rate_limit(f"social-callback:{client_ip(request)}", 30, 600)
    bind = request.cookies.get(bind_cookie(state), "") if state else ""
    peek = await auth_state.peek("social", state)
    if not (peek and bind and hmac.compare_digest(token_hash(bind), str(peek.get("bind")))):
        return _back(None, connect_error="expired")
    flow = await auth_state.take("social", state)
    ws = str(peek.get("ws"))

    def done(r: Response) -> Response:
        r.delete_cookie(bind_cookie(state), path=BIND_PATH)
        return r

    if flow is None:
        return done(_back(ws, connect_error="expired"))
    p = await load_principal(request)
    if p is None or str(p.user.id) != flow["user"] or not p.mfa_ok:
        return done(_back(ws, connect_error="signed_out"))
    if error:
        return done(_back(ws, connect_error="cancelled" if error == "access_denied" else "failed"))
    if not code or len(code) > 4096:
        return done(_back(ws, connect_error="failed"))
    platform, instance = flow["platform"], flow.get("instance", "")
    pl = platforms.PLATFORMS[platform]
    redirect = config.redirect_uri()
    async with db_session(is_admin=True) as s:
        app = (
            await config.mastodon_app(s, instance, redirect)
            if platform == "mastodon"
            else await config.app_config(s, platform)
        )
        hosts = await config.private_hosts(s)
    if app is None:
        return done(_back(ws, connect_error="unavailable"))
    try:
        async with social_http.client(hosts) as http:
            connected = await pl.exchange(
                http, app, code=code, redirect_uri=redirect, code_verifier=flow["verifier"], instance=instance
            )
        if platform == "mastodon":
            for c in connected:
                c.creds["instance"] = instance
        accounts = await _store_accounts(p, uuid.UUID(ws), platform, instance, connected, client_ip(request))
    except PlatformError as e:
        log.warning("social connect to %s failed: %s", platform, e.message)
        async with db_session(is_admin=True) as s:
            await audit(
                s,
                "social.account_connect_failed",
                actor=p.user.id,
                workspace_id=uuid.UUID(ws),
                ip=client_ip(request),
                platform=platform,
            )
        return done(_back(ws, connect_error="failed"))
    except HTTPException as e:
        return done(_back(ws, connect_error="no_accounts" if e.status_code == 400 else "forbidden"))
    return done(_back(ws, connected=str(len(accounts))))


class AccountPatch(BaseModel):
    enabled: bool | None = None
    max_per_day: int | None = None
    min_gap_minutes: int | None = None
    autonomous: bool | None = None
    visibility: str | None = None
    privacy: str | None = None


@router.patch("/social/accounts/{account_id}")
async def update_account(
    account_id: uuid.UUID, body: AccountPatch, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        a = await _account(s, account_id)
        await _manager(s, a.workspace_id, p, "change account settings")
        if p.via_api_key and body.autonomous:
            raise HTTPException(
                403, "Autonomous publishing is switched on by a person in the web app, not with an API key."
            )
        before = service.policy_of(a)
        a.policy = service.clean_policy(a.platform, body.model_dump(exclude_none=True), a.policy)
        if body.enabled is False:
            a.status = "disabled"
        elif body.enabled is True and a.status == "disabled":
            a.status = "active"
        a.updated_at = func.now()
        await audit(
            s,
            "social.account_update",
            actor=p.user.id,
            target_type="social_account",
            target_id=a.id,
            workspace_id=a.workspace_id,
            ip=client_ip(request),
            before=before,
            after=a.policy,
            status=a.status,
        )
        await s.flush()
        await s.refresh(a)
        return service.account_out(a)


async def _revoke(platform: str, account_id: uuid.UUID, blob: bytes) -> None:
    """Best effort, after the response: tell the platform to forget the token."""
    try:
        creds = decrypt_creds(account_id, blob)
        async with db_session(is_admin=True) as s:
            pl = platforms.PLATFORMS[platform]
            app = await config.app_config(s, platform) if pl.needs_admin_app else None
            hosts = await config.private_hosts(s)
        async with social_http.client(hosts) as http:
            await pl.revoke(http, creds, app)
    except Exception as e:
        log.info("could not revoke the %s token of a removed account: %s", platform, type(e).__name__)


@router.delete("/social/accounts/{account_id}", status_code=204)
async def delete_account(
    account_id: uuid.UUID,
    request: Request,
    background: BackgroundTasks,
    p: Principal = Depends(current_principal),
) -> None:
    async with db_session(p.user.id) as s:
        a = await _account(s, account_id)
        ws_id, platform, handle = a.workspace_id, a.platform, a.handle
        await _manager(s, ws_id, p, "remove social accounts")
        busy = await s.scalar(
            select(func.count())
            .select_from(SocialPostTarget)
            .where(SocialPostTarget.account_id == account_id, SocialPostTarget.status == "publishing")
        )
        if busy:
            raise HTTPException(
                409, "A post is being published to this account right now; try again in a minute."
            )
    async with db_session(is_admin=True) as s:
        cred = await s.get(SocialCredential, account_id)
        blob = cred.secret_enc if cred else None
        affected = (
            await s.scalars(select(SocialPostTarget.post_id).where(SocialPostTarget.account_id == account_id))
        ).all()
    async with db_session(p.user.id) as s:
        a = await _account(s, account_id)
        await s.delete(a)
        await audit(s, "social.account_remove", actor=p.user.id, target_type="social_account", target_id=account_id,
                    workspace_id=ws_id, ip=client_ip(request), platform=platform, handle=handle)  # fmt: skip
    # Posts left without any account go back to draft (a post waiting to publish, for example held by a rate
    # limit, included); their schedulers are told so they stop. Posts with other accounts carry on without it.
    async with db_session(is_admin=True) as s:
        for pid in set(affected):
            post = await s.get(SocialPost, pid, with_for_update=True)
            if (
                post
                and post.status in ("scheduled", "pending_approval", "publishing")
                and not await service.targets_of(s, pid)
            ):
                post.status, post.error = "draft", "Its accounts were removed."
                post.version += 1
    for pid in set(affected):
        await service.wake(pid)
    if blob:
        background.add_task(_revoke, platform, account_id, blob)


# ---------------------------------------------------------------------------- settings and kill switch


class SettingsPatch(BaseModel):
    require_approval: bool | None = None
    default_dry_run: bool | None = None
    brand_voice: str | None = Field(default=None, max_length=4000)


@router.get("/workspaces/{ws_id}/social/settings")
async def get_social_settings(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        await _member(s, ws_id, p)
        st = await service.settings_of(s, ws_id)
        return {**service.settings_out(st), "counts": await service.count_by_status(s, ws_id)}


async def _upsert_settings(s, ws_id: uuid.UUID) -> SocialSettings:
    row = await s.get(SocialSettings, ws_id, with_for_update=True)
    if row is None:
        row = SocialSettings(
            workspace_id=ws_id, require_approval=False, paused=False, default_dry_run=False, brand_voice=""
        )
        s.add(row)
    return row


@router.patch("/workspaces/{ws_id}/social/settings")
async def update_social_settings(
    ws_id: uuid.UUID, body: SettingsPatch, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p, "change social settings")
        row = await _upsert_settings(s, ws_id)
        changed = {k: v for k, v in body.model_dump(exclude_none=True).items() if getattr(row, k) != v}
        if p.via_api_key and changed.get("require_approval") is False:
            raise HTTPException(
                403, "Approvals are switched off by a person in the web app, not with an API key."
            )
        for k, v in changed.items():
            setattr(row, k, v.strip() if isinstance(v, str) else v)
        row.updated_by, row.updated_at = p.user.id, func.now()
        await audit(s, "social.settings_update", actor=p.user.id, workspace_id=ws_id, ip=client_ip(request),
                    fields=sorted(changed), require_approval=row.require_approval)  # fmt: skip
        await s.flush()
        return service.settings_out(row)


@router.post("/workspaces/{ws_id}/social/pause")
async def pause_publishing(
    ws_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Kill switch: nothing is published from this workspace until it is resumed."""
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p, "pause publishing")
        row = await _upsert_settings(s, ws_id)
        row.paused, row.paused_by, row.paused_at, row.updated_at = True, p.user.id, func.now(), func.now()
        await audit(s, "social.pause", actor=p.user.id, workspace_id=ws_id, ip=client_ip(request))
        await s.flush()
        await s.refresh(row)
        out = service.settings_out(row)
    return out


class ResumeIn(BaseModel):
    # Posts whose time passed while paused: publish them now (true) or return them to drafts (false).
    publish_overdue: bool = False


@router.post("/workspaces/{ws_id}/social/resume")
async def resume_publishing(
    ws_id: uuid.UUID, body: ResumeIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p, "resume publishing")
        if p.via_api_key:
            raise HTTPException(403, "Publishing is resumed by a person in the web app, not with an API key.")
        row = await _upsert_settings(s, ws_id)
        if not row.paused:
            return {**service.settings_out(row), "returned_to_draft": 0}
        late = await service.overdue(s, ws_id)
        if not body.publish_overdue:
            for post in late:
                post.status, post.version, post.updated_at = "draft", post.version + 1, func.now()
                post.error = "Its time passed while publishing was paused. Schedule it again."
        row.paused, row.paused_by, row.paused_at, row.updated_at = False, None, None, func.now()
        await audit(s, "social.resume", actor=p.user.id, workspace_id=ws_id, ip=client_ip(request),
                    overdue=len(late), publish_overdue=body.publish_overdue)  # fmt: skip
        await s.flush()
        await s.refresh(row)
        out = {**service.settings_out(row), "returned_to_draft": 0 if body.publish_overdue else len(late)}
        to_wake = await service.wake_workspace(s, ws_id)
    for pid in to_wake:
        await service.wake(pid)
    return out


# ---------------------------------------------------------------------------- posts


class MediaRef(BaseModel):
    asset_id: uuid.UUID
    alt: str = Field(default="", max_length=1500)


class TargetRef(BaseModel):
    account_id: uuid.UUID
    text: str = Field(default="", max_length=20000)


def _check_link(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if v and not v.startswith(("https://", "http://")):
        raise ValueError("must be an http(s) link")
    return v


class PostFields(BaseModel):
    body: str | None = Field(default=None, max_length=20000)
    hashtags: list[str] | None = Field(default=None, max_length=30)
    link_url: str | None = Field(default=None, max_length=2000)
    media: list[MediaRef] | None = Field(default=None, max_length=service.MAX_MEDIA)
    targets: list[TargetRef] | None = Field(default=None, max_length=20)
    scheduled_at: datetime | None = None
    dry_run: bool | None = None

    _link = field_validator("link_url")(_check_link)


class PostCreate(PostFields):
    body: str = Field(default="", max_length=20000)


async def _apply(s, post: SocialPost, body: PostFields, ws_id: uuid.UUID) -> None:
    if body.body is not None:
        post.body = body.body
    if body.hashtags is not None:
        post.hashtags = clean_hashtags(body.hashtags)
    if body.link_url is not None:
        post.link_url = body.link_url
    if body.media is not None:
        media = [m.model_dump(mode="json") for m in body.media]
        await service.media_assets(s, ws_id, media)
        post.media = media
    if body.scheduled_at is not None:
        post.scheduled_at = _aware(body.scheduled_at)
    if body.dry_run is not None:
        post.dry_run = body.dry_run
    if body.targets is not None:
        ids = [t.account_id for t in body.targets]
        if len(set(ids)) != len(ids):
            raise HTTPException(422, "The same account is chosen twice.")
        accounts = await service.accounts_by_id(s, ids)
        if any(i not in accounts or accounts[i].workspace_id != ws_id for i in ids):
            raise HTTPException(422, "A chosen account is not connected to this workspace.")
        existing = {t.account_id: t for t in await service.targets_of(s, post.id)} if post.id else {}
        # An account that already has this post (published, or skipped) keeps its record.
        done = [t for aid, t in existing.items() if t.status != "pending" and (
            aid not in accounts or next(r.text for r in body.targets if r.account_id == aid) != t.text)]  # fmt: skip
        if done:
            raise HTTPException(
                409,
                "An account already has this post; it can't be changed or removed. Duplicate the post instead.",
            )
        for aid, t in existing.items():
            if aid not in accounts:
                await s.delete(t)
        for ref in body.targets:
            t = existing.get(ref.account_id)
            if t is None:
                s.add(SocialPostTarget(id=uuid.uuid4(), workspace_id=ws_id, post_id=post.id, account_id=ref.account_id,
                                       text=ref.text, status="pending", attempts=0, result={}, metrics={}))  # fmt: skip
            else:
                t.text = ref.text
    post.updated_at = func.now()


@router.get("/workspaces/{ws_id}/social/posts")
async def list_posts(
    ws_id: uuid.UUID,
    status: list[str] | None = Query(default=None),
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    """Posts, newest first. With `start`/`end` (calendar): posts scheduled or published in that range."""
    async with db_session(p.user.id) as s:
        await _member(s, ws_id, p)
        q = select(SocialPost).where(SocialPost.workspace_id == ws_id)
        if status:
            q = q.where(SocialPost.status.in_(status))
        if start or end:
            when = func.coalesce(SocialPost.published_at, SocialPost.scheduled_at)
            if start:
                q = q.where(when >= _aware(start))
            if end:
                q = q.where(when < _aware(end))
            q = q.order_by(when)
        else:
            q = q.order_by(func.coalesce(SocialPost.scheduled_at, SocialPost.created_at).desc())
        posts = (await s.scalars(q.limit(limit))).all()
        ids = [x.id for x in posts]
        targets: dict[uuid.UUID, list[SocialPostTarget]] = {i: [] for i in ids}
        if ids:
            for t in (
                await s.scalars(select(SocialPostTarget).where(SocialPostTarget.post_id.in_(ids)))
            ).all():
                targets[t.post_id].append(t)
        return [service.post_out(x, targets[x.id]) for x in posts]


@router.post("/workspaces/{ws_id}/social/posts", status_code=201)
async def create_post(ws_id: uuid.UUID, body: PostCreate, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        st = await service.settings_of(s, ws_id)
        post = SocialPost(
            id=uuid.uuid4(),
            workspace_id=ws_id,
            body="",
            hashtags=[],
            link_url="",
            media=[],
            status="draft",
            dry_run=st.default_dry_run if body.dry_run is None else body.dry_run,
            version=1,
            via_api=p.via_api_key,
            created_by=p.user.id,
            review_comment="",
            error="",
        )
        s.add(post)
        await s.flush()
        await _apply(s, post, body, ws_id)
        await s.flush()
        await s.refresh(post)
        return await _full_post(s, post)


@router.post("/workspaces/{ws_id}/social/preview")
async def preview_post(
    ws_id: uuid.UUID, body: PostCreate, p: Principal = Depends(current_principal)
) -> list[dict]:
    """What each target would publish: final text, character count against the limit, and problems."""
    async with db_session(p.user.id) as s:
        await _member(s, ws_id, p)
        media = [m.model_dump(mode="json") for m in body.media or []]
        assets = await service.media_assets(s, ws_id, media)
        items = service.media_items(assets, media)
        ids = [t.account_id for t in body.targets or []]
        accounts = await service.accounts_by_id(s, ids)
        post = SocialPost(
            body=body.body, hashtags=clean_hashtags(body.hashtags or []), link_url=body.link_url or ""
        )
        out = []
        for ref in body.targets or []:
            a = accounts.get(ref.account_id)
            if a is None or a.workspace_id != ws_id:
                continue
            out.append(service.check_target(post, SocialPostTarget(text=ref.text), a, items))
        return out


@router.get("/social/posts/{post_id}")
async def get_post(post_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        await _member(s, post.workspace_id, p)
        return await _full_post(s, post)


@router.patch("/social/posts/{post_id}")
async def update_post(
    post_id: uuid.UUID, body: PostFields, p: Principal = Depends(current_principal)
) -> dict:
    to_wake = False
    notify_ids: list[uuid.UUID] = []
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        role = await _writer(s, post.workspace_id, p)
        post = await _lock(s, post)
        if post.status not in service.EDITABLE:
            raise HTTPException(409, "Published and failed posts can't be edited; duplicate them instead.")
        if not body.model_dump(exclude_none=True):  # nothing to change: no new version, no re-approval
            return await _full_post(s, post)
        if body.scheduled_at is not None and post.status != "draft":
            body.scheduled_at = _when(body.scheduled_at)  # the same rules as scheduling
        was_scheduled = post.status == "scheduled"
        st = await service.settings_of(s, post.workspace_id)
        if was_scheduled and st.require_approval and role not in service.MANAGER_ROLES:
            # A member may not leave a post scheduled where approval is required (the row policy refuses
            # it), so it goes back for approval before any query below flushes the edit.
            post.status = "pending_approval"
        await _apply(s, post, body, post.workspace_id)
        if was_scheduled:
            targets = await service.targets_of(s, post.id)
            if not targets:
                raise HTTPException(422, "Choose at least one account.")
            # Scheduled content is checked again now, not only when it is published.
            accounts_by = await service.accounts_by_id(s, [t.account_id for t in targets])
            bad = [c for c in await service.full_check(s, post, targets) if c["problems"]]
            if bad:
                msgs = [
                    f"{accounts_by[uuid.UUID(c['account_id'])].handle}: {' '.join(c['problems'])}"
                    for c in bad
                ]
                raise HTTPException(422, " · ".join(msgs))
            # Any edit of an approved post (text, accounts, time, or turning a dry run into a real post) by
            # someone who needs approval sends it back for approval.
            if service.needs_approval(st, role, post, list(accounts_by.values()), via_api=p.via_api_key):
                post.status, post.submitted_by, post.submitted_at = "pending_approval", p.user.id, func.now()
                post.reviewed_by, post.reviewed_at = None, None
                notify_ids = [u for u in await service.managers(s, post.workspace_id) if u != p.user.id]
            to_wake = True
        post.version += 1
        await s.flush()
        await s.refresh(post)
        out = await _full_post(s, post)
    if notify_ids:
        await _notify_approvers(post, notify_ids, p)
    if to_wake:
        await service.wake(post_id)
    return out


@router.delete("/social/posts/{post_id}", status_code=204)
async def delete_post(
    post_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        await _writer(s, post.workspace_id, p)
        post = await _lock(s, post)
        if post.status == "publishing":
            raise HTTPException(409, "This post is being published right now.")
        was = post.status
        await s.delete(post)
        await audit(s, "social.post_delete", actor=p.user.id, target_type="social_post", target_id=post_id,
                    workspace_id=post.workspace_id, ip=client_ip(request), status=was)  # fmt: skip
    if was == "scheduled":
        await service.wake(post_id)


async def _notify_approvers(post: SocialPost, users: list[uuid.UUID], p: Principal) -> None:
    who = p.user.name or p.user.email
    when = post.scheduled_at.strftime("%Y-%m-%d %H:%M UTC") if post.scheduled_at else "now"
    await notifications.notify_many(
        [
            notifications.Notice(
                user_id=u,
                type="social_approval",
                title=f"{who} asks you to approve a social post",
                body=f"Scheduled for {when}: {(post.body or '').strip()[:200]}",
                link=service.post_link(post, "queue"),
                workspace_id=post.workspace_id,
                actor_id=p.user.id,
                data={"post_id": str(post.id)},
            )
            for u in users
        ]
    )


class ScheduleIn(BaseModel):
    # None = publish as soon as possible.
    scheduled_at: datetime | None = None
    dry_run: bool | None = None


def _when(value: datetime | None) -> datetime:
    at = _aware(value) or service.now()
    if at < service.now() - timedelta(minutes=1):
        raise HTTPException(422, "Choose a time in the future (or publish now).")
    if at > service.now() + timedelta(days=366):
        raise HTTPException(422, "Posts can be scheduled at most a year ahead.")
    return at


async def _submit(s, post: SocialPost, role: WorkspaceRole, p: Principal, at: datetime) -> list[uuid.UUID]:
    """Validate and move the post to scheduled or pending_approval. Returns approvers to notify."""
    targets = await service.targets_of(s, post.id)
    if not targets:
        raise HTTPException(422, "Choose at least one account.")
    checks = await service.full_check(s, post, targets)
    bad = [c for c in checks if c["problems"]]
    if bad:
        accounts = await service.accounts_by_id(s, [t.account_id for t in targets])
        msgs = [f"{accounts[uuid.UUID(c['account_id'])].handle}: {' '.join(c['problems'])}" for c in bad]
        raise HTTPException(422, " · ".join(msgs))
    st = await service.settings_of(s, post.workspace_id)
    accounts = list((await service.accounts_by_id(s, [t.account_id for t in targets])).values())
    post.scheduled_at, post.version, post.updated_at, post.error = at, post.version + 1, func.now(), ""
    post.submitted_by, post.submitted_at = p.user.id, func.now()
    if service.needs_approval(st, role, post, accounts, via_api=p.via_api_key):
        post.status = "pending_approval"
        post.reviewed_by, post.reviewed_at = None, None
        return [u for u in await service.managers(s, post.workspace_id) if u != p.user.id]
    post.status = "scheduled"
    return []


@router.post("/social/posts/{post_id}/schedule")
async def schedule_post(
    post_id: uuid.UUID, body: ScheduleIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Schedule (or, without a time, publish as soon as possible). Goes to approval when that is required."""
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        role = await _writer(s, post.workspace_id, p)
        post = await _lock(s, post)
        if post.status not in service.EDITABLE:
            raise HTTPException(409, "Only drafts and scheduled posts can be scheduled.")
        if body.dry_run is not None:
            post.dry_run = body.dry_run
        notify_ids = await _submit(s, post, role, p, _when(body.scheduled_at))
        await audit(s, "social.post_schedule", actor=p.user.id, target_type="social_post", target_id=post.id,
                    workspace_id=post.workspace_id, ip=client_ip(request), status=post.status,
                    scheduled_at=post.scheduled_at.isoformat(), dry_run=post.dry_run, via_api=p.via_api_key)  # fmt: skip
        await s.flush()
        await s.refresh(post)
        out = await _full_post(s, post)
    if notify_ids:
        await _notify_approvers(post, notify_ids, p)
    if post.status == "scheduled":
        out["scheduler_started"] = await service.wake(post_id)
    return out


class RescheduleIn(BaseModel):
    scheduled_at: datetime


@router.post("/social/posts/{post_id}/reschedule")
async def reschedule_post(
    post_id: uuid.UUID, body: RescheduleIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Move a post to another time (calendar drag and drop). A member moving an approved post in a workspace that
    requires approval sends it back for approval."""
    at = _when(body.scheduled_at)
    notify_ids: list[uuid.UUID] = []
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        role = await _writer(s, post.workspace_id, p)
        post = await _lock(s, post)
        if post.status not in service.EDITABLE:
            raise HTTPException(409, "Only drafts and scheduled posts can be moved.")
        old = post.scheduled_at
        post.scheduled_at, post.version, post.updated_at = at, post.version + 1, func.now()
        if post.status == "scheduled":
            st = await service.settings_of(s, post.workspace_id)
            accounts = list(
                (
                    await service.accounts_by_id(
                        s, [t.account_id for t in await service.targets_of(s, post.id)]
                    )
                ).values()
            )
            if service.needs_approval(st, role, post, accounts, via_api=p.via_api_key):
                post.status, post.submitted_by, post.submitted_at = "pending_approval", p.user.id, func.now()
                notify_ids = [u for u in await service.managers(s, post.workspace_id) if u != p.user.id]
        await audit(s, "social.post_reschedule", actor=p.user.id, target_type="social_post", target_id=post.id,
                    workspace_id=post.workspace_id, ip=client_ip(request),
                    old=old.isoformat() if old else None, new=at.isoformat(), status=post.status)  # fmt: skip
        await s.flush()
        await s.refresh(post)
        out = await _full_post(s, post)
    if notify_ids:
        await _notify_approvers(post, notify_ids, p)
    await service.wake(post_id)
    return out


@router.post("/social/posts/{post_id}/unschedule")
async def unschedule_post(
    post_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        await _writer(s, post.workspace_id, p)
        # A post in 'publishing' can't be locked by a person (row security leaves it to the system), so it is
        # checked below in the system's context; so is one that started publishing since it was read.
        waiting = post.status == "publishing"
        if not waiting:
            try:
                post = await _lock(s, post)
            except HTTPException:
                waiting = True
        if not waiting:
            if post.status not in ("scheduled", "pending_approval"):
                raise HTTPException(409, "This post is not scheduled.")
            post.status, post.version, post.updated_at = "draft", post.version + 1, func.now()
    if waiting:
        # Held by a rate limit or the kill switch, nothing sent yet: it can still be taken back. Outcome rows
        # are the system's, so the check runs in its context, with every target locked: a publishing attempt
        # either claimed one first (409) or finds the post a draft and stops.
        async with db_session(is_admin=True) as s:
            post = await s.get(SocialPost, post_id, with_for_update=True)
            if post is None:
                raise HTTPException(404, "Post not found")
            targets = (
                await s.scalars(
                    select(SocialPostTarget).where(SocialPostTarget.post_id == post_id).with_for_update()
                )
            ).all()
            if post.status != "publishing" or any(t.status != "pending" for t in targets):
                raise HTTPException(
                    409,
                    "This post is being published (or already went out to some accounts) and can't be unscheduled.",
                )
            post.status, post.version, post.updated_at = "draft", post.version + 1, func.now()
            post.error = ""
            for t in targets:
                t.error = ""
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        await audit(s, "social.post_unschedule", actor=p.user.id, target_type="social_post", target_id=post.id,
                    workspace_id=post.workspace_id, ip=client_ip(request))  # fmt: skip
        await s.flush()
        await s.refresh(post)
        out = await _full_post(s, post)
    await service.wake(post_id)
    return out


class ReviewIn(BaseModel):
    comment: str = Field(default="", max_length=2000)
    # The version the approver looked at: if the post was edited since, approving it is refused (409).
    version: int | None = None


async def _review(post_id: uuid.UUID, body: ReviewIn, request: Request, p: Principal, approve: bool) -> dict:
    if p.via_api_key:
        raise HTTPException(403, "Approvals are made by a person in the web app, not with an API key.")
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        await _manager(s, post.workspace_id, p, "approve social posts")
        post = await _lock(s, post)
        if post.status != "pending_approval":
            raise HTTPException(409, "This post is not waiting for approval.")
        if body.version is not None and body.version != post.version:
            raise HTTPException(
                409,
                {"code": "version_conflict", "message": "The post was changed since you opened it. Review it again.",
                 "version": post.version},
            )  # fmt: skip
        if approve:
            targets = await service.targets_of(s, post.id)
            checks = await service.full_check(s, post, targets)
            if any(c["problems"] for c in checks):
                raise HTTPException(
                    422, "The post has problems that must be fixed before it can be approved."
                )
            if post.scheduled_at is None or post.scheduled_at < service.now():
                post.scheduled_at = service.now()
        post.status = "scheduled" if approve else "draft"
        post.reviewed_by, post.reviewed_at, post.review_comment = p.user.id, func.now(), body.comment.strip()
        post.version, post.updated_at = post.version + 1, func.now()
        await audit(s, "social.post_approve" if approve else "social.post_reject", actor=p.user.id,
                    target_type="social_post", target_id=post.id, workspace_id=post.workspace_id,
                    ip=client_ip(request), comment=body.comment.strip()[:500])  # fmt: skip
        await s.flush()
        await s.refresh(post)
        out = await _full_post(s, post)
        author = post.submitted_by or post.created_by
    if author and author != p.user.id:
        verb = "approved" if approve else "sent back"
        await notifications.notify(
            author,
            "social_review",
            f"{p.user.name or p.user.email} {verb} your social post",
            body=body.comment.strip()[:300],
            link=service.post_link(post),
            workspace_id=post.workspace_id,
            actor_id=p.user.id,
            data={"post_id": str(post.id), "approved": approve},
        )
    if approve:
        out["scheduler_started"] = await service.wake(post_id)
    return out


@router.post("/social/posts/{post_id}/approve")
async def approve_post(
    post_id: uuid.UUID, body: ReviewIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    return await _review(post_id, body, request, p, True)


@router.post("/social/posts/{post_id}/reject")
async def reject_post(
    post_id: uuid.UUID, body: ReviewIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    return await _review(post_id, body, request, p, False)


@router.post("/social/posts/{post_id}/duplicate", status_code=201)
async def duplicate_post(post_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        src = await _post(s, post_id)
        await _writer(s, src.workspace_id, p)
        st = await service.settings_of(s, src.workspace_id)
        post = SocialPost(
            id=uuid.uuid4(), workspace_id=src.workspace_id, body=src.body, hashtags=list(src.hashtags or []),
            link_url=src.link_url, media=list(src.media or []), status="draft", dry_run=st.default_dry_run,
            version=1, via_api=p.via_api_key, created_by=p.user.id, review_comment="", error="",
        )  # fmt: skip
        s.add(post)
        await s.flush()
        live = await service.accounts_by_id(s, [t.account_id for t in await service.targets_of(s, src.id)])
        for t in await service.targets_of(s, src.id):
            if t.account_id in live:
                s.add(SocialPostTarget(id=uuid.uuid4(), workspace_id=post.workspace_id, post_id=post.id, account_id=t.account_id,
                                       text=t.text, status="pending", attempts=0, result={}, metrics={}))  # fmt: skip
        await s.flush()
        await s.refresh(post)
        return await _full_post(s, post)


@router.post("/social/posts/{post_id}/retry")
async def retry_post(post_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    """Publish the accounts that failed again, now. Accounts that already have the post are not touched."""
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        role = await _writer(s, post.workspace_id, p)
        if post.status != "failed":
            raise HTTPException(409, "Only failed posts can be retried.")
        targets = await service.targets_of(s, post.id)
        failed = [t for t in targets if t.status == "failed"]
        accounts = await service.accounts_by_id(s, [t.account_id for t in failed])
        if any(a.status != "active" for a in accounts.values()):
            raise HTTPException(409, "Reconnect or enable the failed accounts first.")
        st = await service.settings_of(s, post.workspace_id)
        approval = service.needs_approval(st, role, post, list(accounts.values()), via_api=p.via_api_key)
        managers = (
            [u for u in await service.managers(s, post.workspace_id) if u != p.user.id] if approval else []
        )
    # Outcome rows are the system's: reset them in its context, after the checks above.
    async with db_session(is_admin=True) as s:
        post = await s.get(SocialPost, post_id, with_for_update=True)
        if post is None:
            raise HTTPException(404, "Post not found")
        if post.status != "failed":
            raise HTTPException(409, "Only failed posts can be retried.")
        for t in await service.targets_of(s, post.id):
            if t.status == "failed":
                t.status, t.error, t.attempts, t.result = "pending", "", 0, {}
        post.status = "pending_approval" if approval else "scheduled"
        post.scheduled_at, post.error, post.version = service.now(), "", post.version + 1
        post.submitted_by, post.submitted_at, post.updated_at = p.user.id, func.now(), func.now()
        await audit(s, "social.post_retry", actor=p.user.id, target_type="social_post", target_id=post.id,
                    workspace_id=post.workspace_id, ip=client_ip(request), status=post.status)  # fmt: skip
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        out = await _full_post(s, post)
    if managers:
        await _notify_approvers(post, managers, p)
    if post.status == "scheduled":
        out["scheduler_started"] = await service.wake(post_id)
    return out


@router.post("/social/posts/{post_id}/metrics", status_code=202)
async def refresh_metrics(post_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    """Read likes, reposts and replies now (otherwise they are read once a day). Poll /api/jobs/{id}."""
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        await _member(s, post.workspace_id, p)
        if post.status not in ("published", "failed") or post.dry_run:
            raise HTTPException(409, "Engagement is only available for posts that were really published.")
    await rate_limit(f"social-metrics:{post_id}", 6, 600)
    return job_out(await create_job(p.user, post.workspace_id, "social.metrics", {"post_id": str(post_id)}))


@router.get("/social/posts/{post_id}/package")
async def publishing_package(post_id: uuid.UUID, p: Principal = Depends(current_principal)) -> Response:
    """A manual publishing package (zip): the final text for every target account and a manifest of the media,
    for platforms or features that can't be published through an API."""
    async with db_session(p.user.id) as s:
        post = await _post(s, post_id)
        await _member(s, post.workspace_id, p)
        targets = await service.targets_of(s, post.id)
        accounts = await service.accounts_by_id(s, [t.account_id for t in targets])
        assets = await service.media_assets(s, post.workspace_id, list(post.media or []))
    buf = io.BytesIO()
    manifest: dict[str, Any] = {
        "post_id": str(post.id),
        "scheduled_at": service.iso(post.scheduled_at),
        "targets": [],
        "media": [],
    }
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("post.txt", post.body or "")
        for t in targets:
            a = accounts.get(t.account_id)
            if a is None:
                continue
            text = service.target_text(post, t, a)
            name = f"{a.platform}-{''.join(ch if ch.isalnum() else '_' for ch in a.handle)[:60]}.txt"
            z.writestr(name, text)
            manifest["targets"].append(
                {
                    "platform": a.platform,
                    "handle": a.handle,
                    "file": name,
                    "status": t.status,
                    "url": t.url or None,
                }
            )
        alts = {str(m["asset_id"]): m.get("alt", "") for m in post.media or []}
        for a in assets:
            manifest["media"].append({"asset_id": str(a.id), "name": a.name, "mime": a.mime, "bytes": a.size_bytes,
                                      "alt": alts.get(str(a.id), ""), "download": f"/api/assets/{a.id}/content"})  # fmt: skip
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="social-post-{str(post.id)[:8]}.zip"'},
    )


# ---------------------------------------------------------------------------- assist, link previews, media


class AssistIn(BaseModel):
    mode: Literal["draft", "rewrite"] = "draft"
    brief: str = Field(default="", max_length=4000)
    text: str = Field(default="", max_length=20000)
    platforms: list[PlatformKey] = Field(default_factory=list, max_length=8)
    tone: str = Field(default="", max_length=200)
    link_url: str = Field(default="", max_length=2000)
    language: str = Field(default="", max_length=40)


@router.post("/workspaces/{ws_id}/social/assist", status_code=202)
async def assist(ws_id: uuid.UUID, body: AssistIn, p: Principal = Depends(current_principal)) -> dict:
    """Draft or rewrite with the local model in the workspace's brand voice. Poll /api/jobs/{id}; the suggestion
    is in `output.suggestion` and nothing is saved."""
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        voice = (await service.settings_of(s, ws_id)).brand_voice or ""
    payload = {**body.model_dump(), "brand_voice": voice}
    return job_out(await create_job(p.user, ws_id, "social.assist", payload))


class LinkIn(BaseModel):
    url: str = Field(min_length=8, max_length=2000)


@router.post("/workspaces/{ws_id}/social/link-preview")
async def link_preview(ws_id: uuid.UUID, body: LinkIn, p: Principal = Depends(current_principal)) -> dict:
    """Title, description and image of a public web page (Open Graph). Needs internet access."""
    async with db_session(p.user.id) as s:
        await _member(s, ws_id, p)
    url = body.url.strip()
    key = "social:preview:" + hashlib.sha256(url.encode()).hexdigest()
    try:
        cached = await valkey().get(key)
    except Exception:
        cached = None
    if cached:
        return json.loads(cached)
    await rate_limit(f"social-preview:{p.user.id}", 60, 600)
    try:
        prev = await links.fetch_preview(url)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        await valkey().set(key, json.dumps(prev), ex=24 * 3600)
    except Exception:
        log.debug("could not cache a link preview", exc_info=True)
    return prev


class PrepareIn(BaseModel):
    asset_id: uuid.UUID
    platform: PlatformKey
    aspect: Literal["1:1", "4:5", "9:16", "16:9", "1.91:1"] | None = None


@router.post("/workspaces/{ws_id}/social/media/prepare", status_code=202)
async def prepare_media(ws_id: uuid.UUID, body: PrepareIn, p: Principal = Depends(current_principal)) -> dict:
    """Adapt an image or video for a platform (format, size, aspect ratio) as a new file. Poll /api/jobs/{id}."""
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        a = await s.get(Asset, body.asset_id)
        if a is None or a.workspace_id != ws_id:
            raise HTTPException(404, "File not found")
        if a.kind not in ("image", "video"):
            raise HTTPException(422, "Only images and videos can be prepared.")
    return job_out(await create_job(p.user, ws_id, "social.media.prepare", body.model_dump(mode="json")))


@router.get("/social/media/{token}/{name}", include_in_schema=False)
async def public_media(token: str, name: str) -> Response:
    """Short-lived public link to one attached image or video, for platforms that download media themselves."""
    ref = links.read_media_token(token)
    if ref is None:
        raise HTTPException(404, "Not found")
    asset_id, ws_id = ref
    async with db_session(is_admin=True) as s:
        a = await s.get(Asset, asset_id)
    if a is None or a.workspace_id != ws_id or a.kind not in ("image", "video"):
        raise HTTPException(404, "Not found")
    return StreamingResponse(
        storage.stream(a.storage_key),
        media_type=a.mime,
        headers={
            "Content-Length": str(a.size_bytes),
            "Cache-Control": "private, max-age=600",
            "Content-Disposition": "inline",
            "X-Robots-Tag": "noindex",
        },
    )


# ---------------------------------------------------------------------------- analytics


@router.get("/workspaces/{ws_id}/social/analytics")
async def analytics(
    ws_id: uuid.UUID, days: int = Query(default=30, ge=1, le=365), p: Principal = Depends(current_principal)
) -> dict:
    """Engagement of really published posts (dry runs excluded), as reported by the platforms. Nothing is sent to
    any third-party analytics service."""
    since = service.now() - timedelta(days=days)
    async with db_session(p.user.id) as s:
        await _member(s, ws_id, p)
        rows = (
            await s.execute(
                select(SocialPostTarget, SocialPost.body)
                .join(SocialPost, SocialPost.id == SocialPostTarget.post_id)
                .where(
                    SocialPost.workspace_id == ws_id,
                    SocialPost.dry_run.is_(False),
                    SocialPostTarget.status == "published",
                    SocialPostTarget.published_at > since,
                )
            )
        ).all()
        accounts = await service.accounts_by_id(s, list({t.account_id for t, _ in rows}))
    per: dict[str, dict[str, Any]] = {}
    top: list[dict[str, Any]] = []
    daily: dict[str, int] = {}
    for t, body in rows:
        m = t.metrics or {}
        a = per.setdefault(
            str(t.account_id),
            {"account_id": str(t.account_id), "posts": 0, "likes": 0, "reposts": 0, "replies": 0, "views": 0},
        )
        a["posts"] += 1
        for k in ("likes", "reposts", "replies", "views"):
            a[k] += int(m.get(k) or 0)
        day = t.published_at.date().isoformat() if t.published_at else ""
        daily[day] = daily.get(day, 0) + 1
        acc = accounts.get(t.account_id)
        top.append({
            "post_id": str(t.post_id), "account_id": str(t.account_id),
            "platform": acc.platform if acc else None, "handle": acc.handle if acc else None,
            "url": t.url or None, "published_at": service.iso(t.published_at), "text": (body or "")[:200],
            "metrics": m, "engagement": sum(int(m.get(k) or 0) for k in ("likes", "reposts", "replies")),
        })  # fmt: skip
    top.sort(key=lambda x: x["engagement"], reverse=True)
    return {
        "days": days,
        "accounts": list(per.values()),
        "top": top[:10],
        "daily": dict(sorted(daily.items())),
    }


# ---------------------------------------------------------------------------- people (for names in the UI)


@router.get("/workspaces/{ws_id}/social/people")
async def people(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict[str, str]:
    """Display names of the workspace's members, for "submitted by" / "approved by"."""
    from virelo.db.models import WorkspaceMember

    async with db_session(p.user.id) as s:
        await _member(s, ws_id, p)
        rows = (
            await s.execute(
                select(User.id, User.name, User.email)
                .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
                .where(WorkspaceMember.workspace_id == ws_id)
            )
        ).all()
    return {str(i): (n or e) for i, n, e in rows}
