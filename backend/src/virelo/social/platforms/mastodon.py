# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mastodon and compatible servers (GoToSocial, Akkoma, Pleroma, ... that implement the Mastodon API).

No administrator setup: when someone connects an account, Virelo registers an OAuth application on that
server (POST /api/v1/apps) and reuses it for later connections. Tokens do not expire.

Publishing uses the `Idempotency-Key` header, so a retry after an unknown outcome does not post twice.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlencode

import httpx

from virelo.social import text as T
from virelo.social.platforms.base import (
    AppConfig,
    Capabilities,
    Connected,
    MediaItem,
    Platform,
    PlatformError,
    Profile,
    PublishRequest,
    PublishResult,
    bearer,
    call,
    check,
    json_of,
)

SCOPES = "read:accounts read:statuses write:media write:statuses"
APP_NAME = "Virelo"
MEDIA_POLL_S = 2.0
MEDIA_POLL_MAX = 60


class Mastodon(Platform):
    key = "mastodon"
    label = "Mastodon"
    auth = "instance_oauth"
    needs_admin_app = False
    idempotent = True
    caps = Capabilities(
        char_limit=500,
        max_images=4,
        max_videos=1,
        image_max_bytes=16 * 1024 * 1024,
        image_max_px=4096,
        video_max_bytes=99 * 1024 * 1024,
        video_mimes=("video/mp4", "video/webm", "video/quicktime"),
        link_card=True,
    )
    notes = "Any Mastodon-compatible server. The server's own character limit is used."
    builds_own_card = True
    noun = "post"

    def char_limit(self, meta: dict[str, Any] | None = None) -> int:
        try:
            return int((meta or {}).get("char_limit") or self.caps.char_limit)
        except (TypeError, ValueError):
            return self.caps.char_limit

    def count(self, text: str) -> int:
        return T.count_mastodon(text)

    # ------------------------------------------------------------------ connecting

    async def register_app(
        self, http: httpx.AsyncClient, instance: str, redirect_uri: str, website: str
    ) -> AppConfig:
        r = await call(
            http,
            "POST",
            f"{instance}/api/v1/apps",
            "Registering Virelo on the server",
            data={
                "client_name": APP_NAME,
                "redirect_uris": redirect_uri,
                "scopes": SCOPES,
                "website": website,
            },
        )
        body = json_of(r, "Registering Virelo on the server")
        if not body.get("client_id") or not body.get("client_secret"):
            raise PlatformError("The server did not return OAuth client credentials.", permanent=True)
        return AppConfig(client_id=str(body["client_id"]), client_secret=str(body["client_secret"]))

    def authorize_url(
        self, app: AppConfig, *, redirect_uri: str, state: str, code_challenge: str, instance: str = ""
    ) -> str:
        q = {
            "client_id": app.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPES,
            "state": state,
            # Mastodon 4.3+ verifies PKCE; older servers ignore these parameters.
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{instance}/oauth/authorize?{urlencode(q)}"

    async def exchange(
        self,
        http: httpx.AsyncClient,
        app: AppConfig,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
        instance: str = "",
    ) -> list[Connected]:
        r = await call(
            http,
            "POST",
            f"{instance}/oauth/token",
            "Signing in to the server",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": app.client_id,
                "client_secret": app.client_secret,
                "redirect_uri": redirect_uri,
                "scope": SCOPES,
                "code_verifier": code_verifier,
            },
        )
        tok = json_of(r, "Signing in to the server")
        access = str(tok.get("access_token") or "")
        if not access:
            raise PlatformError("The server did not return an access token.", permanent=True)
        return [await self.connect_token(http, instance, access, app)]

    async def connect_token(
        self, http: httpx.AsyncClient, instance: str, access: str, app: AppConfig | None = None
    ) -> Connected:
        """Verify a token (from OAuth or pasted by the user) and describe the account."""
        acc = json_of(
            await call(
                http,
                "GET",
                f"{instance}/api/v1/accounts/verify_credentials",
                "Reading the account",
                headers=bearer(access),
            ),
            "Reading the account",
        )
        meta: dict[str, Any] = {"char_limit": await self._char_limit(http, instance)}
        host = httpx.URL(instance).host
        creds: dict[str, Any] = {"access_token": access, "instance": instance}
        if app:
            creds["client_id"], creds["client_secret"] = app.client_id, app.client_secret
        return Connected(
            profile=Profile(
                external_id=str(acc.get("id") or ""),
                handle=f"@{acc.get('username') or acc.get('acct')}@{host}",
                display_name=str(acc.get("display_name") or acc.get("username") or ""),
                avatar_url=str(acc.get("avatar_static") or acc.get("avatar") or ""),
                profile_url=str(acc.get("url") or ""),
                meta=meta,
            ),
            creds=creds,
        )

    async def _char_limit(self, http: httpx.AsyncClient, instance: str) -> int:
        try:
            r = await call(http, "GET", f"{instance}/api/v2/instance", "Reading the server limits")
            if r.is_success:
                cfg = (r.json().get("configuration") or {}).get("statuses") or {}
                if cfg.get("max_characters"):
                    return int(cfg["max_characters"])
            r = await call(http, "GET", f"{instance}/api/v1/instance", "Reading the server limits")
            if r.is_success:
                body = r.json()
                v = body.get("max_toot_chars") or (
                    ((body.get("configuration") or {}).get("statuses") or {}).get("max_characters")
                )
                if v:
                    return int(v)
        except (PlatformError, ValueError, TypeError, AttributeError):
            pass
        return self.caps.char_limit

    async def revoke(self, http: httpx.AsyncClient, creds: dict[str, Any], app: AppConfig | None) -> None:
        instance = creds.get("instance", "")
        if not (instance and creds.get("client_id")):
            return
        await call(
            http,
            "POST",
            f"{instance}/oauth/revoke",
            "Revoking the token",
            data={
                "client_id": creds["client_id"],
                "client_secret": creds.get("client_secret", ""),
                "token": creds["access_token"],
            },
        )

    # ------------------------------------------------------------------ publishing

    async def _upload(self, http: httpx.AsyncClient, instance: str, token: str, m: MediaItem) -> str:
        data = await m.read()
        r = await call(
            http,
            "POST",
            f"{instance}/api/v2/media",
            f"Uploading {m.name}",
            headers=bearer(token),
            files={"file": (m.name, data, m.mime)},
            data={"description": m.alt[:1500]} if m.alt else {},
            timeout=httpx.Timeout(300.0, connect=10.0),
        )
        body = json_of(r, f"Uploading {m.name}")
        media_id = str(body.get("id") or "")
        if not media_id:
            raise PlatformError(f"Uploading {m.name}: no media id returned")
        if r.status_code == 202 or not body.get("url"):
            # Still processing (videos, large images): wait until the server has a URL for it.
            for _ in range(MEDIA_POLL_MAX):
                await asyncio.sleep(MEDIA_POLL_S)
                p = await call(
                    http,
                    "GET",
                    f"{instance}/api/v1/media/{media_id}",
                    "Checking an upload",
                    headers=bearer(token),
                )
                if p.status_code == 200 and p.json().get("url"):
                    break
                if p.status_code not in (200, 206):
                    check(p, "Checking an upload")
            else:
                raise PlatformError(f"The server is still processing {m.name}; try again later.")
        return media_id

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        instance, token = creds["instance"], creds["access_token"]
        media_ids = [await self._upload(http, instance, token, m) for m in req.media]
        body: dict[str, Any] = {"status": req.text, "visibility": req.meta.get("visibility", "public")}
        if media_ids:
            body["media_ids"] = media_ids
        headers = bearer(token)
        if req.idempotency_key:
            headers["Idempotency-Key"] = req.idempotency_key
        r = await call(http, "POST", f"{instance}/api/v1/statuses", "Publishing", headers=headers, json=body)
        st = json_of(r, "Publishing")
        return PublishResult(
            external_id=str(st.get("id") or ""), url=str(st.get("url") or st.get("uri") or "")
        )

    async def metrics(
        self, http: httpx.AsyncClient, creds: dict[str, Any], external_id: str, meta: dict[str, Any]
    ) -> dict[str, int]:
        r = await call(
            http,
            "GET",
            f"{creds['instance']}/api/v1/statuses/{external_id}",
            "Reading engagement",
            headers=bearer(creds["access_token"]),
        )
        st = json_of(r, "Reading engagement")
        return {
            "likes": int(st.get("favourites_count") or 0),
            "reposts": int(st.get("reblogs_count") or 0),
            "replies": int(st.get("replies_count") or 0),
        }
