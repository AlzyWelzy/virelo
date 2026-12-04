# SPDX-License-Identifier: AGPL-3.0-or-later
"""TikTok video posts (Content Posting API, direct post with file upload), with a TikTok developer app
configured by an administrator.

TikTok only lets audited apps publish publicly; until then posts are restricted to "only me" (the privacy
level is chosen from the options TikTok reports for the creator). Access tokens last a day and are refreshed.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlencode

import httpx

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

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
SCOPES = "user.info.basic,video.publish,video.list"
MIN_CHUNK = 5 * 1024 * 1024
CHUNK = 32 * 1024 * 1024
STATUS_POLL_S = 3.0
STATUS_POLL_MAX = 120


def _data(r: httpx.Response, what: str) -> dict[str, Any]:
    body = json_of(r, what)
    err = body.get("error") or {}
    if isinstance(err, dict) and err.get("code") not in (None, "", "ok"):
        code = str(err.get("code"))
        msg = f"{what}: {err.get('message') or code}"
        if code in ("access_token_invalid", "scope_not_authorized", "token_expired"):
            raise PlatformError(msg, auth=True)
        if code in ("rate_limit_exceeded", "spam_risk_too_many_posts"):
            raise PlatformError(msg, retry_after=3600.0)
        raise PlatformError(msg, permanent=True)
    return body.get("data") or {}


def chunks(size: int) -> tuple[int, int]:
    """(chunk_size, count) following TikTok's rules: 5–64 MB chunks, the last one absorbs the remainder."""
    if size <= MIN_CHUNK:
        return size, 1
    chunk = min(CHUNK, size)
    return chunk, max(1, size // chunk)


class TikTok(Platform):
    key = "tiktok"
    label = "TikTok"
    noun = "video"
    caps = Capabilities(
        char_limit=2200,
        max_images=0,
        max_videos=1,
        requires_media=True,
        video_max_bytes=4 * 1024 * 1024 * 1024,
        video_mimes=("video/mp4", "video/quicktime", "video/webm"),
    )
    developer_console = (
        "TikTok for Developers → Manage apps (products: Login Kit, Content Posting API with Direct Post)"
    )
    notes = "Until TikTok audits your app, posts are visible only to the account owner."

    def render(self, body, hashtags, link_url):
        from virelo.social import text as T

        return T.render(body, hashtags, link_url, include_link=False)

    def authorize_url(self, app: AppConfig, *, redirect_uri, state, code_challenge, instance="") -> str:
        q = {
            "client_key": app.client_id,
            "scope": SCOPES,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(q)}"

    async def _token(self, http, data: dict[str, str], what: str) -> dict[str, Any]:
        body = json_of(await call(http, "POST", f"{API}/oauth/token/", what, data=data), what)
        if body.get("error") and not body.get("access_token"):
            raise PlatformError(f"{what}: {body.get('error_description') or body['error']}", permanent=True)
        return body

    async def exchange(self, http, app, *, code, redirect_uri, code_verifier, instance="") -> list[Connected]:
        tok = await self._token(
            http,
            {
                "client_key": app.client_id,
                "client_secret": app.client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
            "Signing in to TikTok",
        )
        access = str(tok.get("access_token") or "")
        if not access:
            raise PlatformError("TikTok did not return an access token.", permanent=True)
        user = (
            _data(
                await call(
                    http,
                    "GET",
                    f"{API}/user/info/?fields=open_id,avatar_url,display_name",
                    "Reading the profile",
                    headers=bearer(access),
                ),
                "Reading the profile",
            ).get("user")
            or {}
        )
        open_id = str(user.get("open_id") or tok.get("open_id") or "")
        name = str(user.get("display_name") or open_id)
        return [
            Connected(
                profile=Profile(
                    external_id=open_id,
                    handle=name,
                    display_name=name,
                    avatar_url=str(user.get("avatar_url") or ""),
                ),
                creds={
                    "access_token": access,
                    "refresh_token": tok.get("refresh_token", ""),
                    "open_id": open_id,
                },
                expires_at=expires_in(tok.get("expires_in")),
            )
        ]

    async def refresh(self, http, creds, app):
        if not creds.get("refresh_token") or app is None:
            return None
        tok = await self._token(
            http,
            {
                "client_key": app.client_id,
                "client_secret": app.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": creds["refresh_token"],
            },
            "Refreshing the TikTok token",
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
            f"{API}/oauth/revoke/",
            "Revoking the token",
            data={
                "client_key": app.client_id,
                "client_secret": app.client_secret,
                "token": creds["access_token"],
            },
        )

    async def _privacy(self, http, token: str, wanted: str) -> str:
        info = _data(
            await call(
                http,
                "POST",
                f"{API}/post/publish/creator_info/query/",
                "Reading posting options",
                headers=bearer(token),
                json={},
            ),
            "Reading posting options",
        )
        options = list(info.get("privacy_level_options") or [])
        if wanted in options:
            return wanted
        if "SELF_ONLY" in options or not options:
            return "SELF_ONLY"
        return options[0]

    async def _upload(self, http, url: str, v: MediaItem, chunk: int, count: int) -> None:
        if not url.startswith("https://"):
            raise PlatformError("TikTok returned an unexpected upload address.", permanent=True)
        for i in range(count):
            start = i * chunk
            end = v.size if i == count - 1 else start + chunk
            data = v.data[start:end] if v.data is not None else await v.read_range(start, end)  # type: ignore[misc]
            check(
                await call(
                    http,
                    "PUT",
                    url,
                    "Uploading the video",
                    headers={"Content-Range": f"bytes {start}-{end - 1}/{v.size}", "Content-Type": v.mime},
                    content=data,
                    timeout=httpx.Timeout(600.0, connect=10.0),
                ),
                "Uploading the video",
            )

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        videos = [m for m in req.media if m.kind == "video"]
        if not videos:
            raise PlatformError("TikTok needs a video.", permanent=True)
        v, token = videos[0], creds["access_token"]
        privacy = await self._privacy(http, token, str(req.meta.get("privacy") or "PUBLIC_TO_EVERYONE"))
        chunk, count = chunks(v.size)
        init = _data(
            await call(
                http,
                "POST",
                f"{API}/post/publish/video/init/",
                "Starting the upload",
                headers=bearer(token),
                json={
                    "post_info": {
                        "title": req.text,
                        "privacy_level": privacy,
                        "disable_comment": False,
                        "disable_duet": False,
                        "disable_stitch": False,
                    },
                    "source_info": {
                        "source": "FILE_UPLOAD",
                        "video_size": v.size,
                        "chunk_size": chunk,
                        "total_chunk_count": count,
                    },
                },
            ),
            "Starting the upload",
        )
        publish_id = str(init.get("publish_id") or "")
        await self._upload(http, str(init.get("upload_url") or ""), v, chunk, count)
        for _ in range(STATUS_POLL_MAX):
            st = _data(
                await call(
                    http,
                    "POST",
                    f"{API}/post/publish/status/fetch/",
                    "Checking the post",
                    headers=bearer(token),
                    json={"publish_id": publish_id},
                ),
                "Checking the post",
            )
            status = st.get("status")
            if status == "PUBLISH_COMPLETE":
                ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
                vid = str(ids[0]) if ids else ""
                user = creds.get("username", "")
                url = f"https://www.tiktok.com/@{user}/video/{vid}" if (vid and user) else ""
                return PublishResult(
                    external_id=vid or publish_id,
                    url=url,
                    extra={"publish_id": publish_id, "privacy": privacy},
                )
            if status == "FAILED":
                raise PlatformError(
                    f"TikTok could not publish the video: {st.get('fail_reason') or 'unknown reason'}",
                    permanent=True,
                )
            await asyncio.sleep(STATUS_POLL_S)
        raise PlatformError("TikTok is still processing the video; check the account later.", permanent=True)

    async def metrics(self, http, creds, external_id, meta) -> dict[str, int]:
        videos = (
            _data(
                await call(
                    http,
                    "POST",
                    f"{API}/video/query/?fields=id,like_count,comment_count,share_count,view_count",
                    "Reading engagement",
                    headers=bearer(creds["access_token"]),
                    json={"filters": {"video_ids": [external_id]}},
                ),
                "Reading engagement",
            ).get("videos")
            or []
        )
        if not videos:
            return {}
        v = videos[0]
        return {
            "likes": int(v.get("like_count") or 0),
            "replies": int(v.get("comment_count") or 0),
            "reposts": int(v.get("share_count") or 0),
            "views": int(v.get("view_count") or 0),
        }
