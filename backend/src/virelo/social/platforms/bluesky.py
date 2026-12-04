# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bluesky (AT Protocol), with a handle and an app password. No administrator setup.

The app password is kept (encrypted) so a session can be re-created when the refresh token has expired.
Each post gets a record key derived from its scheduled time and target id, and the record is looked up before
every attempt, so a retry after an unknown outcome never posts twice.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from virelo.social import text as T
from virelo.social.platforms.base import (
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
    jwt_expiry,
)

DEFAULT_PDS = "https://bsky.social"
POST = "app.bsky.feed.post"
MAX_BYTES = 3000
TID_ALPHABET = "234567abcdefghijklmnopqrstuvwxyz"
APP_PASSWORD_RE = re.compile(r"^[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}$")
THUMB_MAX = 1_000_000


def tid(micros: int, clock_id: int) -> str:
    """A record key in TID syntax: 53 bits of microseconds and 10 bits of clock id, base32-sortable."""
    v = ((micros & ((1 << 53) - 1)) << 10) | (clock_id & 0x3FF)
    out = []
    for _ in range(13):
        out.append(TID_ALPHABET[v & 31])
        v >>= 5
    return "".join(reversed(out))


def stable_rkey(when: datetime, key: str) -> str:
    micros = int(when.timestamp() * 1_000_000)
    clock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:2], "big") & 0x3FF
    return tid(micros, clock)


class Bluesky(Platform):
    key = "bluesky"
    label = "Bluesky"
    auth = "app_password"
    needs_admin_app = False
    idempotent = True
    caps = Capabilities(
        char_limit=300,
        max_images=4,
        max_videos=0,
        image_max_bytes=1_000_000,
        image_max_px=2000,
        image_mimes=("image/jpeg", "image/png", "image/webp"),
        link_card=True,
    )
    notes = "Use an app password (Settings → Privacy and security → App passwords), never your main password."

    def count(self, text: str) -> int:
        return T.count_graphemes(text)

    def problems(self, text: str, media: list[MediaItem], meta: dict[str, Any] | None = None) -> list[str]:
        out = super().problems(text, media, meta)
        if T.utf8_len(text) > MAX_BYTES:
            out.append(f"Text is longer than Bluesky's {MAX_BYTES}-byte limit.")
        return out

    # ------------------------------------------------------------------ sessions

    async def create_session(
        self, http: httpx.AsyncClient, pds: str, identifier: str, app_password: str
    ) -> Connected:
        r = await call(
            http,
            "POST",
            f"{pds}/xrpc/com.atproto.server.createSession",
            "Signing in to Bluesky",
            json={"identifier": identifier, "password": app_password},
        )
        if r.status_code == 401:
            raise PlatformError("Bluesky did not accept this handle and app password.", auth=True, status=401)
        s = json_of(r, "Signing in to Bluesky")
        did, handle = str(s.get("did") or ""), str(s.get("handle") or identifier)
        if not did or not s.get("accessJwt"):
            raise PlatformError("Bluesky did not return a session.", permanent=True)
        creds = {
            "pds": pds,
            "did": did,
            "handle": handle,
            "access_jwt": s["accessJwt"],
            "refresh_jwt": s.get("refreshJwt", ""),
            "identifier": identifier,
            "app_password": app_password,
        }
        profile = Profile(
            external_id=did,
            handle=f"@{handle}",
            display_name=handle,
            profile_url=f"https://bsky.app/profile/{handle}",
        )
        try:
            p = await call(
                http,
                "GET",
                f"{pds}/xrpc/app.bsky.actor.getProfile?actor={quote(did)}",
                "Reading the profile",
                headers=bearer(s["accessJwt"]),
            )
            if p.is_success:
                body = p.json()
                profile.display_name = str(body.get("displayName") or handle)
                profile.avatar_url = str(body.get("avatar") or "")
        except (PlatformError, ValueError):
            pass
        return Connected(profile=profile, creds=creds, expires_at=jwt_expiry(s["accessJwt"]))

    async def refresh(self, http: httpx.AsyncClient, creds: dict[str, Any], app=None):
        pds = creds["pds"]
        if creds.get("refresh_jwt"):
            r = await call(
                http,
                "POST",
                f"{pds}/xrpc/com.atproto.server.refreshSession",
                "Refreshing the Bluesky session",
                headers=bearer(creds["refresh_jwt"]),
            )
            if r.is_success:
                s = r.json()
                new = {
                    **creds,
                    "access_jwt": s["accessJwt"],
                    "refresh_jwt": s.get("refreshJwt", creds["refresh_jwt"]),
                }
                return new, jwt_expiry(s["accessJwt"])
            if r.status_code >= 500 or r.status_code == 429:
                check(r, "Refreshing the Bluesky session")
        # The refresh token expired or was revoked: sign in again with the app password.
        c = await self.create_session(http, pds, creds["identifier"], creds["app_password"])
        return c.creds, c.expires_at

    # ------------------------------------------------------------------ publishing

    async def _blob(
        self, http: httpx.AsyncClient, creds: dict[str, Any], data: bytes, mime: str, what: str
    ) -> dict:
        r = await call(
            http,
            "POST",
            f"{creds['pds']}/xrpc/com.atproto.repo.uploadBlob",
            what,
            headers={**bearer(creds["access_jwt"]), "Content-Type": mime},
            content=data,
        )
        blob = json_of(r, what).get("blob")
        if not isinstance(blob, dict):
            raise PlatformError(f"{what}: no blob returned")
        return blob

    async def _thumb(self, http: httpx.AsyncClient, creds: dict[str, Any], url: str) -> dict | None:
        """Best effort: the link card's image, if it is small enough. Never fails the post."""
        if not url.startswith("https://"):
            return None
        try:
            async with http.stream("GET", url, headers={"Accept": "image/*"}) as r:
                ctype = r.headers.get("content-type", "").split(";")[0].strip()
                if not r.is_success or ctype not in ("image/jpeg", "image/png", "image/webp"):
                    return None
                data = bytearray()
                async for chunk in r.aiter_bytes():
                    data += chunk
                    if len(data) > THUMB_MAX:
                        return None
            return await self._blob(http, creds, bytes(data), ctype, "Uploading the link image")
        except Exception:
            return None

    async def _existing(self, http: httpx.AsyncClient, creds: dict[str, Any], rkey: str) -> bool:
        r = await call(
            http,
            "GET",
            f"{creds['pds']}/xrpc/com.atproto.repo.getRecord?repo={quote(creds['did'])}&collection={POST}&rkey={rkey}",
            "Checking for an earlier attempt",
            headers=bearer(creds["access_jwt"]),
        )
        if r.status_code == 200:
            return True
        if r.status_code in (400, 404):  # RecordNotFound
            return False
        check(r, "Checking for an earlier attempt")
        return False

    def _url(self, creds: dict[str, Any], rkey: str) -> str:
        return f"https://bsky.app/profile/{creds.get('handle') or creds['did']}/post/{rkey}"

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        when = req.stable_time or datetime.now(UTC)
        rkey = stable_rkey(when, req.idempotency_key or str(when.timestamp()))
        uri = f"at://{creds['did']}/{POST}/{rkey}"
        if req.idempotency_key and await self._existing(http, creds, rkey):
            return PublishResult(external_id=uri, url=self._url(creds, rkey), extra={"recovered": True})
        record: dict[str, Any] = {
            "$type": POST,
            "text": req.text,
            "createdAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        facets = T.bluesky_facets(req.text)
        if facets:
            record["facets"] = facets
        if req.meta.get("langs"):
            record["langs"] = list(req.meta["langs"])[:3]
        images = []
        for m in req.media:
            blob = await self._blob(http, creds, await m.read(), m.mime, f"Uploading {m.name}")
            img: dict[str, Any] = {"alt": m.alt[:2000], "image": blob}
            if m.width and m.height:
                img["aspectRatio"] = {"width": m.width, "height": m.height}
            images.append(img)
        if images:
            record["embed"] = {"$type": "app.bsky.embed.images", "images": images}
        elif req.link:
            ext: dict[str, Any] = {
                "uri": req.link.url,
                "title": req.link.title[:300],
                "description": req.link.description[:1000],
            }
            if req.link.image_url and (thumb := await self._thumb(http, creds, req.link.image_url)):
                ext["thumb"] = thumb
            record["embed"] = {"$type": "app.bsky.embed.external", "external": ext}
        r = await call(
            http,
            "POST",
            f"{creds['pds']}/xrpc/com.atproto.repo.createRecord",
            "Publishing",
            headers=bearer(creds["access_jwt"]),
            json={"repo": creds["did"], "collection": POST, "rkey": rkey, "record": record},
        )
        body = json_of(r, "Publishing")
        return PublishResult(external_id=str(body.get("uri") or uri), url=self._url(creds, rkey))

    async def metrics(
        self, http: httpx.AsyncClient, creds: dict[str, Any], external_id: str, meta: dict[str, Any]
    ) -> dict[str, int]:
        r = await call(
            http,
            "GET",
            f"{creds['pds']}/xrpc/app.bsky.feed.getPosts?uris={quote(external_id, safe='')}",
            "Reading engagement",
            headers=bearer(creds["access_jwt"]),
        )
        posts = json_of(r, "Reading engagement").get("posts") or []
        if not posts:
            return {}
        p = posts[0]
        return {
            "likes": int(p.get("likeCount") or 0),
            "reposts": int(p.get("repostCount") or 0) + int(p.get("quoteCount") or 0),
            "replies": int(p.get("replyCount") or 0),
        }
