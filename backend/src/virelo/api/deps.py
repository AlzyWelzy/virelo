# SPDX-License-Identifier: AGPL-3.0-or-later
"""Authentication and authorization dependencies."""

from __future__ import annotations

import ipaddress
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlparse

import redis.asyncio as redis
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import exists, select, update

from virelo.config import get_settings
from virelo.db import db_session, set_actor, xact_lock
from virelo.db.models import ApiKey, Passkey, Session, User, UserStatus
from virelo.security.tokens import token_hash

COOKIE = "virelo_session"


@dataclass
class Principal:
    user: User
    session: Session | None
    via_api_key: bool = False
    # A registered passkey (always user-verified) counts as an enrolled second factor, like TOTP.
    has_passkey: bool = False
    # Which key, when signed in with one.
    api_key_id: uuid.UUID | None = None

    @property
    def mfa_enrolled(self) -> bool:
        return self.user.totp_enabled or self.has_passkey

    @property
    def mfa_ok(self) -> bool:
        if self.via_api_key:
            return True
        return bool(self.session and (self.session.mfa_verified or not self.mfa_enrolled))


async def user_has_passkey(s, user_id) -> bool:
    """Inside a transaction whose RLS user is `user_id`."""
    return bool(await s.scalar(select(exists().where(Passkey.user_id == user_id))))


async def lock_second_factors(s, user_id) -> None:
    """Serialize changes to one user's second factors (authenticator app, passkeys) until the transaction
    ends, so two requests removing different factors at once can't both see the other one still there."""
    await xact_lock(s, f"second-factors:{user_id}")


def _ip(value: str | None) -> str | None:
    """The address in a header value, or None if it is not one (never a client-chosen string)."""
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


@lru_cache(maxsize=8)
def _trusted(spec: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    return tuple(ipaddress.ip_network(x.strip(), strict=False) for x in spec.split(",") if x.strip())


def forwarded_client(
    chain: list[str], trusted: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]
) -> str | None:
    """The right-most X-Forwarded-For address that is not a trusted proxy. Everything left of it may be forged
    by the client; each trusted proxy appends the address it saw. An entry that is not an address stops the walk
    at the last proxy."""
    last = None
    for entry in reversed(chain):
        ip = _ip(entry)
        if ip is None:
            return last
        last = ip
        if not any(ipaddress.ip_address(ip) in n for n in trusted):
            return ip
    return last


def client_ip(request: Request) -> str:
    """The visitor's address, from the source the operator configured (VIRELO_CLIENT_IP_SOURCE)."""
    s = get_settings()
    peer = request.client.host if request.client else ""
    if s.client_ip_source == "cloudflare":
        return _ip(request.headers.get("cf-connecting-ip")) or _ip(request.headers.get("x-real-ip")) or peer
    chain = [x for v in request.headers.getlist("x-forwarded-for") for x in v.split(",") if x.strip()]
    if s.client_ip_source == "direct":
        return (_ip(chain[-1]) if chain else None) or peer
    return forwarded_client(chain, _trusted(s.trusted_proxies)) or peer


@lru_cache
def valkey() -> redis.Redis:
    return redis.from_url(get_settings().valkey_url, decode_responses=True)


def _bucket(key: str, window_s: int) -> str:
    return f"rl:{key}:{int(time.time() // window_s)}"


async def count_hit(key: str, window_s: int) -> int:
    """Add one to a fixed-window counter in Valkey; returns the new count."""
    bucket = _bucket(key, window_s)
    r = valkey()
    n = await r.incr(bucket)
    if n == 1:
        await r.expire(bucket, window_s + 5)
    return int(n)


async def limit_reached(key: str, limit: int, window_s: int) -> bool:
    """Whether a counter fed by `count_hit` (for example with failures only) is at its limit."""
    return int(await valkey().get(_bucket(key, window_s)) or 0) >= limit


def too_many() -> HTTPException:
    return HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again shortly.")


async def rate_limit(key: str, limit: int, window_s: int) -> None:
    """Fixed-window counter in Valkey, counting every call. Raises 429 when exceeded."""
    if await count_hit(key, window_s) > limit:
        raise too_many()


def check_origin(request: Request) -> None:
    """Reject cross-site state-changing requests made with the session cookie."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    # Only a Virelo key skips it: a browser can't attach one on its own, unlike other Bearer values.
    if request.headers.get("authorization", "").startswith("Bearer vk_"):
        return
    origin = request.headers.get("origin")
    if not origin:
        # Browsers always send Origin on cross-site POSTs; same-origin fetches may omit it.
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Cross-site request refused")
        return
    allowed = urlparse(get_settings().public_url)
    o = urlparse(origin)
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    if (o.scheme, o.netloc) != (allowed.scheme, allowed.netloc) and o.netloc != host:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cross-site request refused")


async def load_principal(request: Request) -> Principal | None:
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer vk_"):
        key = auth.removeprefix("Bearer ").strip()
        async with db_session() as s:
            ak = await s.scalar(
                select(ApiKey).where(ApiKey.key_hash == token_hash(key), ApiKey.revoked_at.is_(None))
            )
            # An inference key only works on the model gateway (/v1, /anthropic): an IDE or coding agent holding
            # it cannot read files, chats or settings. An expired key works nowhere.
            if (
                not ak
                or ak.kind != "api"
                or (ak.expires_at is not None and ak.expires_at <= datetime.now(UTC))
            ):
                return None
            user = await s.get(User, ak.user_id)
            await s.execute(update(ApiKey).where(ApiKey.id == ak.id).values(last_used_at=datetime.now(UTC)))
            if not user or user.status != UserStatus.active:
                return None
            await set_actor(s, user.id)
            has_passkey = await user_has_passkey(s, user.id)
        return Principal(user=user, session=None, via_api_key=True, has_passkey=has_passkey, api_key_id=ak.id)

    token = request.cookies.get(COOKIE)
    if not token:
        return None
    now = datetime.now(UTC)
    async with db_session() as s:
        sess = await s.get(Session, token_hash(token))
        if not sess or sess.expires_at < now:
            return None
        user = await s.get(User, sess.user_id)
        if not user or user.status != UserStatus.active:
            return None
        if now - sess.last_seen_at > timedelta(minutes=5):
            sess.last_seen_at = now
        await set_actor(s, user.id)
        has_passkey = await user_has_passkey(s, user.id)
    return Principal(user=user, session=sess, has_passkey=has_passkey)


async def current_principal(request: Request) -> Principal:
    check_origin(request)
    p = await load_principal(request)
    if p is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in required")
    if not p.mfa_ok:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, detail={"code": "mfa_required", "message": "Enter your MFA code"}
        )
    request.state.principal = p
    return p


async def superadmin(p: Principal = Depends(current_principal)) -> Principal:
    if not p.user.is_superadmin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator access required")
    # Also for API keys: an administrator without a second factor must not reach the admin APIs by any
    # route, or one stolen password plus a key created with it would be enough.
    if not p.mfa_enrolled:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "mfa_setup_required", "message": "Administrators must enable MFA first"},
        )
    return p
