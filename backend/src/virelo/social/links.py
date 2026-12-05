# SPDX-License-Identifier: AGPL-3.0-or-later
"""Link previews (Open Graph) and short-lived public media links.

Link previews are fetched through the SSRF-safe client (public addresses only, at most 3 redirects, each one
checked again, 512 KB of HTML, 8 s). Only the page's title, description and image *URL* are kept; the image is
not downloaded here.

Public media links exist for platforms that download media themselves (Instagram). A link is an encrypted,
expiring token naming one asset of one workspace; nothing else can be fetched with it.
"""

from __future__ import annotations

import base64
import contextlib
import json
import time
import uuid
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from virelo.config import get_settings
from virelo.security import crypto
from virelo.social.http import client

PREVIEW_MAX_BYTES = 512 * 1024
PREVIEW_TIMEOUT = httpx.Timeout(8.0, connect=5.0)
MEDIA_LINK_PURPOSE = "social-media-link"
MEDIA_LINK_TTL_S = 3 * 3600


class _Meta(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.props: dict[str, str] = {}
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):  # type: ignore[override]
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content") and key not in self.props:
                self.props[key] = a["content"].strip()
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):  # type: ignore[override]
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):  # type: ignore[override]
        if self._in_title and len(self.title) < 500:
            self.title += data


def parse_preview(html: str, url: str) -> dict[str, str]:
    p = _Meta()
    # html.parser is lenient and does not raise on malformed markup; a parse that still fails on odd input
    # (e.g. AssertionError on a broken declaration) keeps whatever was read before the error.
    with contextlib.suppress(Exception):
        p.feed(html)
    g = p.props.get
    image = g("og:image") or g("og:image:url") or g("twitter:image") or ""
    if image:
        image = urljoin(url, image)
        if not image.startswith(("https://", "http://")):
            image = ""
    return {
        "url": g("og:url") or url,
        "title": " ".join((g("og:title") or g("twitter:title") or p.title).split())[:300],
        "description": " ".join(
            (g("og:description") or g("twitter:description") or g("description") or "").split()
        )[:1000],
        "image_url": image[:2000],
        "site_name": (g("og:site_name") or httpx.URL(url).host)[:200],
    }


async def fetch_preview(url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, str]:
    """Raises ValueError with a user-facing message."""
    try:
        u = httpx.URL(url.strip())
    except (httpx.InvalidURL, ValueError, TypeError):
        raise ValueError("Enter a full http(s) link.") from None
    if u.scheme not in ("http", "https") or not u.host or u.userinfo:
        raise ValueError("Enter a full http(s) link.")
    current = str(u)
    async with client(transport_=transport, timeout=PREVIEW_TIMEOUT) as http:
        http.headers["Accept"] = "text/html,application/xhtml+xml"
        for _ in range(4):
            try:
                async with http.stream("GET", current) as r:
                    if r.is_redirect and r.headers.get("location"):
                        current = urljoin(current, r.headers["location"])
                        if not current.startswith(("http://", "https://")):
                            raise ValueError("The link redirects somewhere that can't be previewed.")
                        continue
                    if not r.is_success:
                        raise ValueError(f"The page answered with HTTP {r.status_code}.")
                    if "html" not in r.headers.get("content-type", ""):
                        return {
                            "url": current,
                            "title": "",
                            "description": "",
                            "image_url": "",
                            "site_name": httpx.URL(current).host,
                        }
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) >= PREVIEW_MAX_BYTES:
                            break
                    return parse_preview(body.decode(r.encoding or "utf-8", errors="replace"), current)
            except httpx.HTTPError as e:
                msg = str(e)
                if "private or internal" in msg:
                    raise ValueError("Links to private or internal addresses can't be previewed.") from e
                raise ValueError("The page could not be reached.") from e
            except (OSError, httpx.InvalidURL, UnicodeError) as e:
                # A name that does not resolve (socket.gaierror) or a malformed host is not a server error.
                raise ValueError("The page could not be reached.") from e
    raise ValueError("Too many redirects.")


# ---------------------------------------------------------------------------- public media links


def media_token(asset_id: uuid.UUID, workspace_id: uuid.UUID, ttl_s: int = MEDIA_LINK_TTL_S) -> str:
    raw = json.dumps({"a": str(asset_id), "w": str(workspace_id), "e": int(time.time()) + ttl_s})
    return base64.urlsafe_b64encode(crypto.encrypt(raw, MEDIA_LINK_PURPOSE)).rstrip(b"=").decode()


def read_media_token(token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """(asset_id, workspace_id) for a valid, unexpired token; None otherwise."""
    if not token or len(token) > 400:
        return None
    try:
        blob = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        d = json.loads(crypto.decrypt_str(blob, MEDIA_LINK_PURPOSE))
        if int(d["e"]) < time.time():
            return None
        return uuid.UUID(d["a"]), uuid.UUID(d["w"])
    except Exception:
        return None


def media_url(asset_id: uuid.UUID, workspace_id: uuid.UUID, name: str) -> str:
    from urllib.parse import quote

    base = get_settings().public_url.rstrip("/")
    return f"{base}/api/social/media/{media_token(asset_id, workspace_id)}/{quote(name)}"
