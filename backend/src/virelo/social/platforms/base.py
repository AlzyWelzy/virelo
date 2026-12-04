# SPDX-License-Identifier: AGPL-3.0-or-later
"""The adapter interface every social platform implements, and shared helpers.

Adapters are stateless: they get an httpx client (the SSRF-safe one in production, an httpx.MockTransport in
tests), the account's decrypted credentials and a publish request, and return results or raise
`PlatformError`. They never touch the database, never log tokens and never follow redirects.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import httpx

from virelo.social import text as T


class PlatformError(Exception):
    """A failed platform call.

    permanent: retrying the same request cannot help (validation, permissions, a deleted account).
    auth: the credentials are no longer accepted; the account needs to be reconnected.
    retry_after: seconds the platform asked us to wait (rate limits).
    """

    def __init__(
        self,
        message: str,
        *,
        permanent: bool = False,
        auth: bool = False,
        retry_after: float | None = None,
        status: int | None = None,
        maybe_sent: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.permanent = permanent or auth
        self.auth = auth
        self.retry_after = retry_after
        self.status = status
        # The final publish request may have reached the platform (the connection broke after sending).
        self.maybe_sent = maybe_sent


@dataclass
class AppConfig:
    """Administrator-supplied (or, for Mastodon, auto-registered) OAuth client."""

    client_id: str
    client_secret: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Profile:
    external_id: str
    handle: str
    display_name: str = ""
    avatar_url: str = ""
    profile_url: str = ""
    platform: str = ""  # set when one connection yields accounts on another platform (Facebook -> Instagram)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Connected:
    profile: Profile
    creds: dict[str, Any]
    expires_at: datetime | None = None


@dataclass
class MediaItem:
    asset_id: str
    name: str
    mime: str
    kind: str  # image | video
    size: int
    alt: str = ""
    width: int | None = None
    height: int | None = None
    data: bytes | None = None
    # Reads bytes [start, end) of the stored object (end exclusive); used for chunked video uploads.
    read_range: Callable[[int, int], Awaitable[bytes]] | None = None
    # A short-lived public URL of the file, for platforms that fetch media themselves (Instagram).
    public_url: str = ""

    async def read(self) -> bytes:
        if self.data is None:
            if self.read_range is None:
                raise PlatformError(f"The file {self.name} could not be read.")
            self.data = await self.read_range(0, self.size)
        return self.data


@dataclass
class LinkCard:
    url: str
    title: str = ""
    description: str = ""
    image_url: str = ""


@dataclass
class PublishRequest:
    text: str
    media: list[MediaItem] = field(default_factory=list)
    link: LinkCard | None = None
    # Stable per target: platforms that support it use it to make retries safe.
    idempotency_key: str = ""
    # Stable across retries of the same target (its scheduled time); used to derive record keys.
    stable_time: datetime | None = None
    meta: dict[str, Any] = field(default_factory=dict)  # the account's meta


@dataclass
class PublishResult:
    external_id: str
    url: str
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Capabilities:
    char_limit: int
    max_images: int
    max_videos: int
    requires_media: bool = False
    image_max_bytes: int = 8 * 1024 * 1024
    image_max_px: int = 4096
    image_mimes: tuple[str, ...] = ("image/jpeg", "image/png", "image/webp", "image/gif")
    video_max_bytes: int = 512 * 1024 * 1024
    video_mimes: tuple[str, ...] = ("video/mp4", "video/quicktime")
    link_card: bool = False
    metrics: bool = True
    mix_images_and_video: bool = False
    # Allowed width/height range for images (0 = any). Images outside it are centre-cropped into it.
    aspect_min: float = 0.0
    aspect_max: float = 0.0


class Platform:
    key: ClassVar[str] = ""
    label: ClassVar[str] = ""
    # "oauth": admin app + browser authorization; "instance_oauth": OAuth app registered on the fly on the
    # user's server (Mastodon); "app_password": handle + app password (Bluesky).
    auth: ClassVar[str] = "oauth"
    needs_admin_app: ClassVar[bool] = True
    # Whether retrying a publish after an unknown outcome is safe (the platform de-duplicates).
    idempotent: ClassVar[bool] = False
    caps: ClassVar[Capabilities]
    developer_console: ClassVar[str] = ""
    notes: ClassVar[str] = ""
    # The platform's own word for one publication, for the UI.
    noun: ClassVar[str] = "post"
    # The platform builds link cards itself from the URL in the text, so Virelo never fetches the page.
    builds_own_card: ClassVar[bool] = False

    # ------------------------------------------------------------------ text

    def char_limit(self, meta: dict[str, Any] | None = None) -> int:
        return self.caps.char_limit

    def count(self, text: str) -> int:
        return T.count_codepoints(text)

    def render(self, body: str, hashtags: list[str], link_url: str) -> str:
        return T.render(body, hashtags, link_url)

    def problems(self, text: str, media: list[MediaItem], meta: dict[str, Any] | None = None) -> list[str]:
        """Reasons this text and media cannot be published here (empty list = fine)."""
        out: list[str] = []
        limit = self.char_limit(meta)
        n = self.count(text)
        if n > limit:
            out.append(f"Text is {n} characters; {self.label} allows {limit}.")
        images = [m for m in media if m.kind == "image"]
        videos = [m for m in media if m.kind == "video"]
        other = [m for m in media if m.kind not in ("image", "video")]
        if other:
            out.append(f"{self.label} only accepts images and videos ({other[0].name} is neither).")
        if images and self.caps.max_images == 0:
            out.append(f"{self.label} does not accept images here.")
        elif len(images) > self.caps.max_images:
            out.append(f"{self.label} allows at most {self.caps.max_images} images.")
        if videos and self.caps.max_videos == 0:
            out.append(f"Videos can't be published to {self.label} through its API yet.")
        elif len(videos) > self.caps.max_videos:
            out.append(f"{self.label} allows at most {self.caps.max_videos} video(s).")
        if images and videos and not self.caps.mix_images_and_video:
            out.append(f"{self.label} can't mix images and videos in one {self.noun}.")
        for v in videos:
            if v.size > self.caps.video_max_bytes:
                mb = self.caps.video_max_bytes // (1024 * 1024)
                out.append(f"{v.name} is larger than {self.label}'s {mb} MB video limit.")
            if v.mime not in self.caps.video_mimes:
                out.append(f"{v.name}: {self.label} needs MP4 video (convert it first).")
        if self.caps.requires_media and not media:
            out.append(f"{self.label} needs at least one image or video.")
        if not text.strip() and not media:
            out.append("Write something or attach media.")
        return out

    # ------------------------------------------------------------------ publishing

    def describe(self, req: PublishRequest) -> dict[str, Any]:
        """What would be sent (dry run). Never contains media bytes or credentials."""
        return {
            "platform": self.key,
            "text": req.text,
            "characters": self.count(req.text),
            "media": [
                {"asset_id": m.asset_id, "name": m.name, "mime": m.mime, "bytes": m.size, "alt": m.alt}
                for m in req.media
            ],
            "link": req.link.url if req.link else None,
        }

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        raise NotImplementedError

    async def metrics(
        self, http: httpx.AsyncClient, creds: dict[str, Any], external_id: str, meta: dict[str, Any]
    ) -> dict[str, int]:
        return {}

    async def refresh(
        self, http: httpx.AsyncClient, creds: dict[str, Any], app: AppConfig | None
    ) -> tuple[dict[str, Any], datetime | None] | None:
        """New credentials when they can and should be refreshed; None when there is nothing to refresh."""
        return None

    async def revoke(self, http: httpx.AsyncClient, creds: dict[str, Any], app: AppConfig | None) -> None:
        return None

    # ------------------------------------------------------------------ connecting

    def authorize_url(
        self, app: AppConfig, *, redirect_uri: str, state: str, code_challenge: str, instance: str = ""
    ) -> str:
        raise NotImplementedError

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
        raise NotImplementedError


# ---------------------------------------------------------------------------- helpers


def now() -> datetime:
    return datetime.now(UTC)


def expires_in(seconds: Any) -> datetime | None:
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return None
    return now() + timedelta(seconds=max(0, s)) if s > 0 else None


def jwt_expiry(token: str) -> datetime | None:
    """The `exp` claim of a JWT, read without verifying it (only used to know when to refresh)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
        return datetime.fromtimestamp(int(exp), UTC) if exp else None
    except Exception:
        return None


def _retry_after(r: httpx.Response) -> float | None:
    for h in ("retry-after", "x-rate-limit-reset", "x-ratelimit-reset", "ratelimit-reset"):
        v = r.headers.get(h)
        if not v:
            continue
        try:
            f = float(v)
        except ValueError:
            try:
                from email.utils import parsedate_to_datetime

                return max(0.0, (parsedate_to_datetime(v) - now()).total_seconds())
            except (TypeError, ValueError):
                continue
        # Large values are epoch timestamps (X, Mastodon's reset header is ISO and handled above).
        return max(0.0, f - now().timestamp()) if f > 1e9 else f
    return None


def _message(r: httpx.Response) -> str:
    try:
        body = r.json()
    except Exception:
        return (r.text or "")[:300]
    if isinstance(body, dict):
        for k in ("error_description", "message", "error", "detail", "title"):
            v = body.get(k)
            if isinstance(v, str) and v:
                return v[:300]
            if isinstance(v, dict) and isinstance(v.get("message"), str):
                return v["message"][:300]
        errors = body.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            return str(errors[0].get("message") or errors[0].get("detail") or errors[0])[:300]
    return json.dumps(body)[:300]


def check(r: httpx.Response, what: str) -> httpx.Response:
    """Raise a classified PlatformError for an unsuccessful response."""
    if r.is_success:
        return r
    msg = f"{what}: HTTP {r.status_code}"
    detail = _message(r)
    if detail:
        msg += f" ({detail})"
    if r.status_code == 401:
        raise PlatformError(msg, auth=True, status=401)
    if r.status_code == 429:
        raise PlatformError(msg, retry_after=_retry_after(r) or 60.0, status=429)
    if r.status_code in (408, 425) or r.status_code >= 500:
        raise PlatformError(msg, status=r.status_code)
    if r.is_redirect:
        raise PlatformError(msg + " (unexpected redirect)", permanent=True, status=r.status_code)
    raise PlatformError(msg, permanent=True, status=r.status_code)


def json_of(r: httpx.Response, what: str) -> dict[str, Any]:
    check(r, what)
    try:
        body = r.json()
    except Exception as e:
        raise PlatformError(f"{what}: the response was not JSON") from e
    if not isinstance(body, dict):
        raise PlatformError(f"{what}: unexpected response")
    return body


PUBLISHING = "Publishing"  # the `what` of every adapter's final create request


async def call(http: httpx.AsyncClient, method: str, url: str, what: str, **kw: Any) -> httpx.Response:
    """One request; network problems become retryable PlatformErrors (never with the token in the text)."""
    final = what == PUBLISHING
    try:
        return await http.request(method, url, **kw)
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        if "private or internal" in (str(e) or ""):
            raise PlatformError(
                f"{what}: refused, the server resolves to a private address", permanent=True
            ) from e
        raise PlatformError(f"{what}: could not connect") from e
    except httpx.TimeoutException as e:
        raise PlatformError(f"{what}: timed out", maybe_sent=final) from e
    except (httpx.ReadError, httpx.RemoteProtocolError, httpx.WriteError) as e:
        raise PlatformError(f"{what}: the connection broke", maybe_sent=final) from e
    except (httpx.HTTPError, OSError, ValueError) as e:
        text = str(e) or type(e).__name__
        if "private or internal" in text:
            raise PlatformError(
                f"{what}: refused, the server resolves to a private address", permanent=True
            ) from e
        raise PlatformError(f"{what}: {type(e).__name__}") from e


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge
