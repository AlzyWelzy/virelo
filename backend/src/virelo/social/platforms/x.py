# SPDX-License-Identifier: AGPL-3.0-or-later
"""X (formerly Twitter): API v2 with OAuth 2.0 (authorization code + PKCE, confidential client).

Needs an X developer app configured by an administrator. Access tokens last two hours; refresh tokens rotate
(each can be used once), so refreshing is serialised per account by the caller. Images are uploaded through the
v2 media endpoint. Engagement (likes, reposts, replies) comes from the tweet's public metrics.
"""

from __future__ import annotations

import base64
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
    expires_in,
    json_of,
)

AUTH_URL = "https://x.com/i/oauth2/authorize"
API = "https://api.x.com"
SCOPES = "tweet.read tweet.write users.read media.write offline.access"


def _basic(app: AppConfig) -> dict[str, str]:
    raw = f"{app.client_id}:{app.client_secret}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


class X(Platform):
    key = "x"
    label = "X"
    caps = Capabilities(
        char_limit=280,
        max_images=4,
        max_videos=0,
        image_max_bytes=5 * 1024 * 1024,
        image_max_px=4096,
        image_mimes=("image/jpeg", "image/png", "image/webp", "image/gif"),
    )
    developer_console = (
        "X Developer Portal → Projects & Apps → User authentication settings (OAuth 2.0, Web App)"
    )
    notes = "Posting limits depend on your X API access level; set a matching daily limit on each account."

    def count(self, text: str) -> int:
        return T.count_x(text)

    def authorize_url(
        self, app: AppConfig, *, redirect_uri: str, state: str, code_challenge: str, instance: str = ""
    ) -> str:
        q = {
            "response_type": "code",
            "client_id": app.client_id,
            "redirect_uri": redirect_uri,
            "scope": SCOPES,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{AUTH_URL}?{urlencode(q)}"

    async def _token(
        self, http: httpx.AsyncClient, app: AppConfig, data: dict[str, str], what: str
    ) -> dict[str, Any]:
        return json_of(
            await call(http, "POST", f"{API}/2/oauth2/token", what, headers=_basic(app), data=data), what
        )

    async def exchange(self, http, app, *, code, redirect_uri, code_verifier, instance="") -> list[Connected]:
        tok = await self._token(
            http,
            app,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
                "client_id": app.client_id,
            },
            "Signing in to X",
        )
        access = str(tok.get("access_token") or "")
        if not access:
            raise PlatformError("X did not return an access token.", permanent=True)
        me = (
            json_of(
                await call(
                    http,
                    "GET",
                    f"{API}/2/users/me?user.fields=profile_image_url,name,username",
                    "Reading the profile",
                    headers=bearer(access),
                ),
                "Reading the profile",
            ).get("data")
            or {}
        )
        username = str(me.get("username") or "")
        return [
            Connected(
                profile=Profile(
                    external_id=str(me.get("id") or ""),
                    handle=f"@{username}",
                    display_name=str(me.get("name") or username),
                    avatar_url=str(me.get("profile_image_url") or ""),
                    profile_url=f"https://x.com/{username}" if username else "",
                    meta={"username": username},
                ),
                creds={
                    "access_token": access,
                    "refresh_token": tok.get("refresh_token", ""),
                    "username": username,
                },
                expires_at=expires_in(tok.get("expires_in")),
            )
        ]

    async def refresh(self, http, creds, app):
        if not creds.get("refresh_token") or app is None:
            return None
        tok = await self._token(
            http,
            app,
            {
                "grant_type": "refresh_token",
                "refresh_token": creds["refresh_token"],
                "client_id": app.client_id,
            },
            "Refreshing the X token",
        )
        new = {
            **creds,
            "access_token": tok["access_token"],
            "refresh_token": tok.get("refresh_token", creds["refresh_token"]),
        }
        return new, expires_in(tok.get("expires_in"))

    async def revoke(self, http, creds, app):
        if app is None:
            return
        await call(
            http,
            "POST",
            f"{API}/2/oauth2/revoke",
            "Revoking the token",
            headers=_basic(app),
            data={"token": creds.get("refresh_token") or creds["access_token"], "client_id": app.client_id},
        )

    async def _media(self, http: httpx.AsyncClient, token: str, m: MediaItem) -> str:
        r = await call(
            http,
            "POST",
            f"{API}/2/media/upload",
            f"Uploading {m.name}",
            headers=bearer(token),
            files={"media": (m.name, await m.read(), m.mime)},
            data={"media_category": "tweet_image", "media_type": m.mime},
            timeout=httpx.Timeout(300.0, connect=10.0),
        )
        body = json_of(r, f"Uploading {m.name}")
        data = body.get("data") or body
        media_id = str(data.get("id") or data.get("media_id_string") or "")
        if not media_id:
            raise PlatformError(f"Uploading {m.name}: no media id returned")
        if m.alt:
            await call(
                http,
                "POST",
                f"{API}/2/media/metadata",
                "Adding alt text",
                headers=bearer(token),
                json={"id": media_id, "metadata": {"alt_text": {"text": m.alt[:1000]}}},
            )
        return media_id

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        token = creds["access_token"]
        body: dict[str, Any] = {"text": req.text}
        ids = [await self._media(http, token, m) for m in req.media]
        if ids:
            body["media"] = {"media_ids": ids}
        r = await call(http, "POST", f"{API}/2/tweets", "Publishing", headers=bearer(token), json=body)
        data = json_of(r, "Publishing").get("data") or {}
        tid = str(data.get("id") or "")
        if not tid:
            raise PlatformError("X accepted the post but did not return its id.", permanent=True)
        user = creds.get("username") or "i"
        return PublishResult(external_id=tid, url=f"https://x.com/{user}/status/{tid}")

    async def metrics(self, http, creds, external_id, meta) -> dict[str, int]:
        r = await call(
            http,
            "GET",
            f"{API}/2/tweets/{external_id}?tweet.fields=public_metrics",
            "Reading engagement",
            headers=bearer(creds["access_token"]),
        )
        m = (json_of(r, "Reading engagement").get("data") or {}).get("public_metrics") or {}
        out = {
            "likes": int(m.get("like_count") or 0),
            "reposts": int(m.get("retweet_count") or 0) + int(m.get("quote_count") or 0),
            "replies": int(m.get("reply_count") or 0),
        }
        if m.get("impression_count") is not None:
            out["views"] = int(m["impression_count"])
        return out
