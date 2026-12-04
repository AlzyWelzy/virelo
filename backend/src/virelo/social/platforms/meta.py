# SPDX-License-Identifier: AGPL-3.0-or-later
"""Facebook Pages and Instagram professional accounts, through one Meta app (Graph API).

Connecting signs in with Facebook once; every Page the person manages becomes a "facebook" account and every
Instagram professional account linked to one of those Pages an "instagram" account (only the kind that was
asked for is added). Page access tokens obtained from a long-lived user token do not expire.

Instagram fetches media itself from a URL, so Virelo hands it short-lived, unguessable links under its own
public address; that address must be reachable from the internet for Instagram posts to work.
"""

from __future__ import annotations

import asyncio
import json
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
    call,
    json_of,
)

GRAPH_VERSION = "v23.0"
SCOPES = "pages_show_list,pages_manage_posts,pages_read_engagement,instagram_basic,instagram_content_publish,business_management"
CONTAINER_POLL_S = 3.0
CONTAINER_POLL_MAX = 100


def _v(creds: dict[str, Any]) -> str:
    return str(creds.get("_api_version") or GRAPH_VERSION)


def graph(creds: dict[str, Any] | None = None) -> str:
    return f"https://graph.facebook.com/{_v(creds or {})}"


class _Meta(Platform):
    """Shared Meta login: authorise once, list Pages and linked Instagram accounts."""

    app_key = "facebook"
    developer_console = (
        "Meta for Developers → My Apps (use case: Manage everything on your Page / Instagram API)"
    )

    def authorize_url(
        self, app: AppConfig, *, redirect_uri: str, state: str, code_challenge: str, instance: str = ""
    ) -> str:
        q = {
            "client_id": app.client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": SCOPES,
            "response_type": "code",
        }
        return f"https://www.facebook.com/{_v(app.extra)}/dialog/oauth?{urlencode(q)}"

    async def exchange(self, http, app, *, code, redirect_uri, code_verifier, instance="") -> list[Connected]:
        base = graph(app.extra)
        short = json_of(
            await call(
                http,
                "GET",
                f"{base}/oauth/access_token",
                "Signing in to Facebook",
                params={
                    "client_id": app.client_id,
                    "client_secret": app.client_secret,
                    "redirect_uri": redirect_uri,
                    "code": code,
                },
            ),
            "Signing in to Facebook",
        )
        long = json_of(
            await call(
                http,
                "GET",
                f"{base}/oauth/access_token",
                "Getting a long-lived token",
                params={
                    "grant_type": "fb_exchange_token",
                    "client_id": app.client_id,
                    "client_secret": app.client_secret,
                    "fb_exchange_token": short.get("access_token", ""),
                },
            ),
            "Getting a long-lived token",
        )
        user_token = str(long.get("access_token") or short.get("access_token") or "")
        pages = (
            json_of(
                await call(
                    http,
                    "GET",
                    f"{base}/me/accounts",
                    "Listing your Pages",
                    params={
                        "fields": "id,name,access_token,picture{url},link,instagram_business_account{id,username,name,profile_picture_url}",
                        "limit": "100",
                        "access_token": user_token,
                    },
                ),
                "Listing your Pages",
            ).get("data")
            or []
        )
        out: list[Connected] = []
        for p in pages:
            token = str(p.get("access_token") or "")
            if not token or not p.get("id"):
                continue
            out.append(
                Connected(
                    profile=Profile(
                        platform="facebook",
                        external_id=str(p["id"]),
                        handle=str(p.get("name") or p["id"]),
                        display_name=str(p.get("name") or ""),
                        avatar_url=str(((p.get("picture") or {}).get("data") or {}).get("url") or ""),
                        profile_url=str(p.get("link") or f"https://www.facebook.com/{p['id']}"),
                        meta={"page_id": str(p["id"])},
                    ),
                    creds={"page_id": str(p["id"]), "access_token": token},
                )
            )
            ig = p.get("instagram_business_account") or {}
            if ig.get("id"):
                username = str(ig.get("username") or "")
                out.append(
                    Connected(
                        profile=Profile(
                            platform="instagram",
                            external_id=str(ig["id"]),
                            handle=f"@{username}" if username else str(ig["id"]),
                            display_name=str(ig.get("name") or username),
                            avatar_url=str(ig.get("profile_picture_url") or ""),
                            profile_url=f"https://www.instagram.com/{username}/" if username else "",
                            meta={"page_id": str(p["id"]), "ig_user_id": str(ig["id"])},
                        ),
                        creds={"page_id": str(p["id"]), "ig_user_id": str(ig["id"]), "access_token": token},
                    )
                )
        return out


class Facebook(_Meta):
    key = "facebook"
    label = "Facebook Page"
    caps = Capabilities(
        char_limit=63206,
        max_images=10,
        max_videos=1,
        image_max_bytes=10 * 1024 * 1024,
        image_max_px=8000,
        image_mimes=("image/jpeg", "image/png", "image/gif"),
        video_max_bytes=200 * 1024 * 1024,
        link_card=True,
    )
    builds_own_card = True

    async def _photo(
        self, http, creds, m: MediaItem, *, published: bool, caption: str = ""
    ) -> dict[str, Any]:
        data = {"published": "true" if published else "false", "access_token": creds["access_token"]}
        if caption:
            data["caption"] = caption
        if m.alt:
            data["alt_text_custom"] = m.alt[:1000]
        return json_of(
            await call(
                http,
                "POST",
                f"{graph(creds)}/{creds['page_id']}/photos",
                f"Uploading {m.name}",
                data=data,
                files={"source": (m.name, await m.read(), m.mime)},
                timeout=httpx.Timeout(300.0, connect=10.0),
            ),
            f"Uploading {m.name}",
        )

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        page = creds["page_id"]
        videos = [m for m in req.media if m.kind == "video"]
        images = [m for m in req.media if m.kind == "image"]
        if videos:
            v = videos[0]
            body = json_of(
                await call(
                    http,
                    "POST",
                    f"https://graph-video.facebook.com/{_v(creds)}/{page}/videos",
                    "Uploading the video",
                    data={"description": req.text, "access_token": creds["access_token"]},
                    files={"source": (v.name, await v.read(), v.mime)},
                    timeout=httpx.Timeout(900.0, connect=10.0),
                ),
                "Uploading the video",
            )
            vid = str(body.get("id") or "")
            return PublishResult(external_id=vid, url=f"https://www.facebook.com/{page}/videos/{vid}")
        if len(images) == 1:
            body = await self._photo(http, creds, images[0], published=True, caption=req.text)
            pid = str(body.get("post_id") or body.get("id") or "")
            return PublishResult(external_id=pid, url=f"https://www.facebook.com/{pid}")
        data: dict[str, Any] = {"message": req.text, "access_token": creds["access_token"]}
        for i, m in enumerate(images):
            photo = await self._photo(http, creds, m, published=False)
            data[f"attached_media[{i}]"] = json.dumps({"media_fbid": photo.get("id")})
        if req.link and not images:
            data["link"] = req.link.url
        body = json_of(
            await call(http, "POST", f"{graph(creds)}/{page}/feed", "Publishing", data=data), "Publishing"
        )
        pid = str(body.get("id") or "")
        if not pid:
            raise PlatformError("Facebook accepted the post but did not return its id.", permanent=True)
        return PublishResult(external_id=pid, url=f"https://www.facebook.com/{pid}")

    async def metrics(self, http, creds, external_id, meta) -> dict[str, int]:
        body = json_of(
            await call(
                http,
                "GET",
                f"{graph(creds)}/{external_id}",
                "Reading engagement",
                params={
                    "fields": "reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0),shares",
                    "access_token": creds["access_token"],
                },
            ),
            "Reading engagement",
        )
        return {
            "likes": int(((body.get("reactions") or {}).get("summary") or {}).get("total_count") or 0),
            "replies": int(((body.get("comments") or {}).get("summary") or {}).get("total_count") or 0),
            "reposts": int((body.get("shares") or {}).get("count") or 0),
        }


class Instagram(_Meta):
    key = "instagram"
    label = "Instagram"
    caps = Capabilities(
        char_limit=2200,
        max_images=10,
        max_videos=1,
        requires_media=True,
        image_max_bytes=8 * 1024 * 1024,
        image_max_px=1440,
        image_mimes=("image/jpeg",),
        video_max_bytes=300 * 1024 * 1024,
        video_mimes=("video/mp4", "video/quicktime"),
        aspect_min=0.8,
        aspect_max=1.91,
    )
    notes = "Needs a professional (business or creator) account linked to a Facebook Page, and a public Virelo address."

    def render(self, body: str, hashtags: list[str], link_url: str) -> str:
        from virelo.social import text as T

        return T.render(body, hashtags, link_url, include_link=False)  # links in captions are not clickable

    def problems(self, text, media, meta=None) -> list[str]:
        out = super().problems(text, media, meta)
        from virelo.social import text as T

        if len(T.hashtags_in(text)) > 30:
            out.append("Instagram allows at most 30 hashtags.")
        return out

    async def _container(self, http, creds, params: dict[str, Any], what: str) -> str:
        body = json_of(
            await call(
                http,
                "POST",
                f"{graph(creds)}/{creds['ig_user_id']}/media",
                what,
                data={**params, "access_token": creds["access_token"]},
            ),
            what,
        )
        cid = str(body.get("id") or "")
        if not cid:
            raise PlatformError(f"{what}: no container id returned")
        return cid

    async def _wait(self, http, creds, cid: str) -> None:
        for _ in range(CONTAINER_POLL_MAX):
            body = json_of(
                await call(
                    http,
                    "GET",
                    f"{graph(creds)}/{cid}",
                    "Waiting for Instagram to process the media",
                    params={"fields": "status_code,status", "access_token": creds["access_token"]},
                ),
                "Waiting for Instagram to process the media",
            )
            code = body.get("status_code")
            if code in ("FINISHED", "PUBLISHED"):
                return
            if code in ("ERROR", "EXPIRED"):
                raise PlatformError(
                    f"Instagram could not process the media: {body.get('status') or code}", permanent=True
                )
            await asyncio.sleep(CONTAINER_POLL_S)
        raise PlatformError("Instagram is still processing the media; try again later.")

    def _url_of(self, m: MediaItem) -> str:
        if not m.public_url:
            raise PlatformError(
                "Instagram downloads media from a public link, and this installation has no public address "
                "reachable from the internet.",
                permanent=True,
            )
        return m.public_url

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        if not req.media:
            raise PlatformError("Instagram needs an image or a video.", permanent=True)
        if len(req.media) == 1:
            m = req.media[0]
            params: dict[str, Any] = {"caption": req.text}
            if m.kind == "video":
                params.update(media_type="REELS", video_url=self._url_of(m))
            else:
                params["image_url"] = self._url_of(m)
                if m.alt:
                    params["alt_text"] = m.alt[:1000]
            cid = await self._container(http, creds, params, "Preparing the post")
        else:
            children = []
            for m in req.media:
                p: dict[str, Any] = {"is_carousel_item": "true"}
                if m.kind == "video":
                    p.update(media_type="VIDEO", video_url=self._url_of(m))
                else:
                    p["image_url"] = self._url_of(m)
                child = await self._container(http, creds, p, f"Preparing {m.name}")
                await self._wait(http, creds, child)
                children.append(child)
            cid = await self._container(
                http,
                creds,
                {"media_type": "CAROUSEL", "children": ",".join(children), "caption": req.text},
                "Preparing the carousel",
            )
        await self._wait(http, creds, cid)
        body = json_of(
            await call(
                http,
                "POST",
                f"{graph(creds)}/{creds['ig_user_id']}/media_publish",
                "Publishing",
                data={"creation_id": cid, "access_token": creds["access_token"]},
            ),
            "Publishing",
        )
        mid = str(body.get("id") or "")
        url = ""
        try:
            link = await call(
                http,
                "GET",
                f"{graph(creds)}/{mid}",
                "Reading the link",
                params={"fields": "permalink", "access_token": creds["access_token"]},
            )
            if link.is_success:
                url = str(link.json().get("permalink") or "")
        except PlatformError:
            pass
        return PublishResult(external_id=mid, url=url)

    async def metrics(self, http, creds, external_id, meta) -> dict[str, int]:
        body = json_of(
            await call(
                http,
                "GET",
                f"{graph(creds)}/{external_id}",
                "Reading engagement",
                params={"fields": "like_count,comments_count", "access_token": creds["access_token"]},
            ),
            "Reading engagement",
        )
        return {"likes": int(body.get("like_count") or 0), "replies": int(body.get("comments_count") or 0)}
