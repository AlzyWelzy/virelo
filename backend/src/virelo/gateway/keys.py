# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gateway authentication: Virelo API keys from `Authorization: Bearer` or `x-api-key`, with their limits.

Both kinds of key work here: an 'inference' key (made for IDEs and coding agents; the rest of the Virelo API
refuses it) and an 'api' key (the full API, which includes inference). A revoked or expired key, or one whose
owner is no longer active, is refused. Lookups are cached for a few seconds, so revoking takes effect within
CACHE_S seconds.
"""

from __future__ import annotations

import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select, update

from virelo.api.deps import count_hit, limit_reached
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import ApiKey, User, UserStatus
from virelo.security.tokens import token_hash

CACHE_S = 5.0
CACHE_MAX = 10000
FAIL_WINDOW_S = 60
PROTOCOLS = (
    "openai_chat",
    "openai_responses",
    "openai_completions",
    "anthropic",
    "embeddings",
    "rerank",
    "fim",
)


@dataclass(frozen=True)
class KeyContext:
    key_id: uuid.UUID
    user_id: uuid.UUID
    kind: str
    is_superadmin: bool
    allowed_models: tuple[str, ...] = ()
    allowed_protocols: tuple[str, ...] = ()
    requests_per_minute: int | None = None
    tokens_per_day: int | None = None
    quotas: dict = field(default_factory=dict, compare=False, hash=False)

    def may_use_model(self, alias: str) -> bool:
        return not self.allowed_models or alias in self.allowed_models

    def may_use_protocol(self, protocol: str) -> bool:
        return not self.allowed_protocols or protocol in self.allowed_protocols


class AuthError(Exception):
    def __init__(self, status: int, message: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers or {}


def key_from_headers(headers) -> str | None:
    auth = headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip() or None
    return (headers.get("x-api-key") or "").strip() or None


# Least recently used first, so a full cache drops its oldest entries rather than everything.
_cache: OrderedDict[str, tuple[float, KeyContext | None, str]] = OrderedDict()
_last_used_written: dict[uuid.UUID, float] = {}


async def _lookup(key: str) -> tuple[KeyContext | None, str]:
    async with db_session(is_admin=True) as s:
        ak = await s.scalar(select(ApiKey).where(ApiKey.key_hash == token_hash(key)))
        if ak is None or ak.revoked_at is not None:
            return None, "Invalid or revoked API key."
        if ak.expires_at is not None and ak.expires_at <= datetime.now(UTC):
            return None, "This API key has expired."
        user = await s.get(User, ak.user_id)
        if user is None or user.status != UserStatus.active:
            return None, "The account this key belongs to is not active."
        now = time.monotonic()
        if now - _last_used_written.get(ak.id, 0) > 60:
            _last_used_written[ak.id] = now
            await s.execute(update(ApiKey).where(ApiKey.id == ak.id).values(last_used_at=datetime.now(UTC)))
        return (
            KeyContext(
                key_id=ak.id,
                user_id=user.id,
                kind=ak.kind,
                is_superadmin=bool(user.is_superadmin),
                allowed_models=tuple(ak.allowed_models or ()),
                allowed_protocols=tuple(ak.allowed_protocols or ()),
                requests_per_minute=ak.requests_per_minute,
                tokens_per_day=ak.tokens_per_day,
                quotas=dict(user.quotas or {}),
            ),
            "",
        )


def _remember(digest: str, entry: tuple[float, KeyContext | None, str]) -> None:
    _cache[digest] = entry
    _cache.move_to_end(digest)
    while len(_cache) > CACHE_MAX:
        _cache.popitem(last=False)


async def _refuse(ip: str, message: str) -> AuthError:
    # Count wrong keys per address, so nobody can try keys at full speed.
    if ip:
        await count_hit(f"gw-badkey:{ip}", FAIL_WINDOW_S)
    return AuthError(401, message)


async def authenticate(headers, ip: str = "") -> KeyContext:
    key = key_from_headers(headers)
    if not key:
        raise AuthError(401, "Missing API key. Send 'Authorization: Bearer <key>' or 'x-api-key: <key>'.")
    digest = token_hash(key)
    hit = _cache.get(digest)
    now = time.monotonic()
    if hit and hit[1] is not None and now - hit[0] < CACHE_S:
        _cache.move_to_end(digest)
        return hit[1]
    # Anything other than a known good key: refuse an address that already sent too many wrong ones.
    if ip and await limit_reached(f"gw-badkey:{ip}", get_settings().gateway_bad_key_limit, FAIL_WINDOW_S):
        raise AuthError(
            429,
            "Too many invalid API keys from this address. Try again shortly.",
            {"retry-after": str(FAIL_WINDOW_S)},
        )
    if not key.startswith("vk_") or len(key) > 200:
        raise await _refuse(ip, "Invalid API key.")
    if hit and now - hit[0] < CACHE_S:
        ctx, why = hit[1], hit[2]
    else:
        ctx, why = await _lookup(key)
        _remember(digest, (now, ctx, why))
    if ctx is None:
        raise await _refuse(ip, why)
    return ctx


def forget_cache() -> None:
    _cache.clear()
