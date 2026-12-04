# SPDX-License-Identifier: AGPL-3.0-or-later
"""YouTube uploads (Data API v3, resumable upload) with a Google OAuth client configured by an administrator.

The first line of the text becomes the title (at most 100 characters), the whole text the description. Google
makes videos uploaded through unverified API projects private until the project passes an audit; the default
privacy can be set per account policy ("public", "unlisted" or "private").
"""

from __future__ import annotations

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
    expires_in,
    json_of,
)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
CHUNK = 16 * 1024 * 1024  # a multiple of 256 KiB, as the resumable protocol requires


class YouTube(Platform):
    key = "youtube"
    label = "YouTube"
    noun = "video"
    caps = Capabilities(
        char_limit=5000,
        max_images=0,
        max_videos=1,
        requires_media=True,
        video_max_bytes=4 * 1024 * 1024 * 1024,
        video_mimes=("video/mp4", "video/quicktime", "video/webm", "video/x-matroska"),
    )
    developer_console = "Google Cloud console → APIs & Services (enable YouTube Data API v3) → Credentials → OAuth client (Web application)"
    notes = "Uploads from unverified Google API projects stay private until Google audits the project."

    def render(self, body: str, hashtags: list[str], link_url: str) -> str:
        return T.render(body, hashtags, link_url)

    def problems(self, text, media, meta=None) -> list[str]:
        out = super().problems(text, media, meta)
        title, _ = T.split_title(text)
        if not title:
            out.append("The first line is the video title; it can't be empty.")
        if T.utf8_len(text) > 5000:
            out.append("YouTube descriptions are limited to 5000 bytes.")
        return out

    def authorize_url(self, app: AppConfig, *, redirect_uri, state, code_challenge, instance="") -> str:
        q = {
            "client_id": app.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{AUTH_URL}?{urlencode(q)}"

    async def exchange(self, http, app, *, code, redirect_uri, code_verifier, instance="") -> list[Connected]:
        tok = json_of(
            await call(
                http,
                "POST",
                TOKEN_URL,
                "Signing in to Google",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": app.client_id,
                    "client_secret": app.client_secret,
                    "code_verifier": code_verifier,
                },
            ),
            "Signing in to Google",
        )
        access = str(tok.get("access_token") or "")
        if not access:
            raise PlatformError("Google did not return an access token.", permanent=True)
        items = (
            json_of(
                await call(
                    http,
                    "GET",
                    f"{API}/channels?part=snippet&mine=true",
                    "Reading your channel",
                    headers=bearer(access),
                ),
                "Reading your channel",
            ).get("items")
            or []
        )
        if not items:
            raise PlatformError("This Google account has no YouTube channel.", permanent=True)
        ch = items[0]
        sn = ch.get("snippet") or {}
        custom = str(sn.get("customUrl") or "")
        return [
            Connected(
                profile=Profile(
                    external_id=str(ch.get("id") or ""),
                    handle=custom or str(sn.get("title") or ch.get("id")),
                    display_name=str(sn.get("title") or ""),
                    avatar_url=str(((sn.get("thumbnails") or {}).get("default") or {}).get("url") or ""),
                    profile_url=f"https://www.youtube.com/{custom}"
                    if custom
                    else f"https://www.youtube.com/channel/{ch.get('id')}",
                ),
                creds={"access_token": access, "refresh_token": tok.get("refresh_token", "")},
                expires_at=expires_in(tok.get("expires_in")),
            )
        ]

    async def refresh(self, http, creds, app):
        if not creds.get("refresh_token") or app is None:
            return None
        tok = json_of(
            await call(
                http,
                "POST",
                TOKEN_URL,
                "Refreshing the Google token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": creds["refresh_token"],
                    "client_id": app.client_id,
                    "client_secret": app.client_secret,
                },
            ),
            "Refreshing the Google token",
        )
        return {**creds, "access_token": tok["access_token"]}, expires_in(tok.get("expires_in"))

    async def revoke(self, http, creds, app):
        await call(
            http,
            "POST",
            "https://oauth2.googleapis.com/revoke",
            "Revoking the token",
            data={"token": creds.get("refresh_token") or creds["access_token"]},
        )

    async def _upload(
        self, http: httpx.AsyncClient, token: str, location: str, v: MediaItem
    ) -> dict[str, Any]:
        if not location.startswith("https://"):
            raise PlatformError("YouTube returned an unexpected upload address.", permanent=True)
        start = 0
        while True:
            end = min(start + CHUNK, v.size)
            chunk = v.data[start:end] if v.data is not None else await v.read_range(start, end)  # type: ignore[misc]
            r = await call(
                http,
                "PUT",
                location,
                "Uploading the video",
                headers={
                    **bearer(token),
                    "Content-Range": f"bytes {start}-{end - 1}/{v.size}",
                    "Content-Type": v.mime,
                },
                content=chunk,
                timeout=httpx.Timeout(600.0, connect=10.0),
            )
            if r.status_code == 308:  # resume incomplete
                rng = r.headers.get("range", "")
                start = int(rng.rsplit("-", 1)[-1]) + 1 if rng else end
                continue
            return json_of(r, "Uploading the video")

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        videos = [m for m in req.media if m.kind == "video"]
        if not videos:
            raise PlatformError("YouTube needs a video.", permanent=True)
        v = videos[0]
        if v.data is None and v.read_range is None:
            raise PlatformError("The video could not be read.", permanent=True)
        title, description = T.split_title(req.text)
        meta = {
            "snippet": {
                "title": title,
                "description": description,
                "tags": T.hashtags_in(req.text)[:30],
                "categoryId": "22",
            },
            "status": {"privacyStatus": req.meta.get("privacy", "public"), "selfDeclaredMadeForKids": False},
        }
        r = await call(
            http,
            "POST",
            f"{UPLOAD}?uploadType=resumable&part=snippet,status",
            "Starting the upload",
            headers={
                **bearer(creds["access_token"]),
                "X-Upload-Content-Type": v.mime,
                "X-Upload-Content-Length": str(v.size),
            },
            json=meta,
        )
        check(r, "Starting the upload")
        body = await self._upload(http, creds["access_token"], r.headers.get("location", ""), v)
        vid = str(body.get("id") or "")
        if not vid:
            raise PlatformError(
                "YouTube accepted the upload but did not return the video id.", permanent=True
            )
        return PublishResult(external_id=vid, url=f"https://www.youtube.com/watch?v={vid}")

    async def metrics(self, http, creds, external_id, meta) -> dict[str, int]:
        items = (
            json_of(
                await call(
                    http,
                    "GET",
                    f"{API}/videos?part=statistics&id={external_id}",
                    "Reading engagement",
                    headers=bearer(creds["access_token"]),
                ),
                "Reading engagement",
            ).get("items")
            or []
        )
        st = (items[0].get("statistics") or {}) if items else {}
        return {
            "likes": int(st.get("likeCount") or 0),
            "replies": int(st.get("commentCount") or 0),
            "views": int(st.get("viewCount") or 0),
        }
