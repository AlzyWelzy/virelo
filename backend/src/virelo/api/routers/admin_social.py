# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administration of social platforms: developer-app credentials and the local-server allow-list.

Superadmin with MFA only; every change is audited. Platforms that need a developer app (LinkedIn, X, Meta,
YouTube, TikTok) stay off until an administrator enters the app's credentials and enables them. Client secrets
are stored encrypted and never returned (responses only say whether one is set). Mastodon and Bluesky need no
app and are on by default; they can be switched off here.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from virelo.api.deps import Principal, client_ip, superadmin
from virelo.db import db_session
from virelo.db.models_social import SocialAccount
from virelo.services.audit import audit
from virelo.social import config, platforms
from virelo.social.http import normalise_private_host

router = APIRouter(prefix="/admin/social", tags=["admin"], dependencies=[Depends(superadmin)])

VERSION_RE = re.compile(r"^(v\d{1,2}\.\d|\d{6})$")


async def _platform_out(s, key: str, counts: dict[str, int]) -> dict:
    p = platforms.PLATFORMS[key]
    st = await config.platform_state(s, key)
    akey = platforms.app_key(key)
    return {
        "key": key,
        "label": p.label,
        "auth": p.auth,
        "needs_admin_app": p.needs_admin_app,
        "app_key": akey,
        "shares_app_with": akey if akey != key else None,
        "enabled": st.enabled,
        "usable": st.usable,
        "client_id": st.client_id if akey == key else "",
        "client_secret_set": st.client_secret_set,
        "api_version": st.extra.get("api_version", ""),
        "redirect_uri": config.redirect_uri(),
        "developer_console": p.developer_console,
        "notes": p.notes,
        "connected_accounts": counts.get(key, 0),
    }


@router.get("/platforms")
async def list_platforms() -> dict:
    async with db_session(is_admin=True) as s:
        counts = dict(
            (
                await s.execute(select(SocialAccount.platform, func.count()).group_by(SocialAccount.platform))
            ).all()
        )
        out = [await _platform_out(s, k, counts) for k in platforms.PLATFORMS]
        hosts = sorted(await config.private_hosts(s))
    return {"platforms": out, "private_hosts": hosts, "redirect_uri": config.redirect_uri()}


class PlatformIn(BaseModel):
    enabled: bool | None = None
    client_id: str | None = Field(default=None, max_length=500)
    # Write-only. Omit or null to keep the stored secret.
    client_secret: str | None = Field(default=None, max_length=2000)
    api_version: str | None = Field(default=None, max_length=20)


@router.put("/platforms/{key}")
async def update_platform(
    key: str, body: PlatformIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    if key not in platforms.PLATFORMS:
        raise HTTPException(404, "Unknown platform")
    pl = platforms.PLATFORMS[key]
    akey = platforms.app_key(key)
    if akey != key and (body.client_id is not None or body.client_secret or body.api_version is not None):
        raise HTTPException(400, f"{pl.label} uses the app configured for {platforms.PLATFORMS[akey].label}.")
    if not pl.needs_admin_app and (body.client_id or body.client_secret or body.api_version):
        raise HTTPException(400, f"{pl.label} needs no developer app.")
    if body.api_version and not VERSION_RE.match(body.api_version.strip()):
        raise HTTPException(422, "The API version looks like v23.0 (Meta) or 202610 (LinkedIn).")
    async with db_session(is_admin=True) as s:
        await config.put_platform(
            s,
            key,
            enabled=body.enabled,
            client_id=body.client_id,
            client_secret=body.client_secret,
            api_version=body.api_version,
            actor=p.user.id,
        )
        await s.flush()
        st = await config.platform_state(s, key)
        if st.enabled and pl.needs_admin_app and not st.configured:
            raise HTTPException(400, "Enter the client ID and client secret before enabling this platform.")
        changed = [f for f in ("enabled", "client_id", "api_version") if getattr(body, f) is not None]
        if body.client_secret:
            changed.append("client_secret")
        await audit(s, "admin.social_platform_update", actor=p.user.id, target_type="social_platform", target_id=key,
                    ip=client_ip(request), fields=changed, enabled=st.enabled)  # fmt: skip
        counts = dict(
            (
                await s.execute(select(SocialAccount.platform, func.count()).group_by(SocialAccount.platform))
            ).all()
        )
        return await _platform_out(s, key, counts)


class NetworkIn(BaseModel):
    private_hosts: list[str] = Field(default_factory=list, max_length=50)


@router.put("/network")
async def update_network(body: NetworkIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    """Local Mastodon-compatible servers or Bluesky PDSes that may be reached at private addresses."""
    try:
        hosts = sorted({normalise_private_host(h) for h in body.private_hosts if h.strip()})
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    async with db_session(is_admin=True) as s:
        before = sorted(await config.private_hosts(s))
        await config.put_private_hosts(s, hosts, p.user.id)
        await audit(
            s,
            "admin.social_network_update",
            actor=p.user.id,
            ip=client_ip(request),
            before=before,
            after=hosts,
        )
    return {"private_hosts": hosts}
