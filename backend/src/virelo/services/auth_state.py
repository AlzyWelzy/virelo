# SPDX-License-Identifier: AGPL-3.0-or-later
"""Short-lived, single-use state for sign-in ceremonies (SSO state/nonce/PKCE, WebAuthn challenges).

Kept in Valkey with a TTL and consumed with GETDEL, so every value can be used at most once and expires
on its own. `peek` reads without consuming, for checks that must pass before a value may be used up. Values are small JSON objects; bytes (challenges) are stored base64url-encoded by the caller.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from virelo.api.deps import valkey


class _Store(Protocol):
    async def set(self, key: str, value: str, ex: int, nx: bool = False) -> Any: ...
    async def get(self, key: str) -> str | None: ...
    async def getdel(self, key: str) -> str | None: ...


def _store() -> _Store:
    return valkey()


def _key(kind: str, key: str) -> str:
    return f"authflow:{kind}:{key}"


async def put(kind: str, key: str, value: dict[str, Any], ttl_s: int) -> None:
    await _store().set(_key(kind, key), json.dumps(value), ex=ttl_s)


def _decode(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


async def take(kind: str, key: str) -> dict[str, Any] | None:
    """Return and delete the value; None if it never existed, expired or was already used."""
    if not key or len(key) > 200:
        return None
    return _decode(await _store().getdel(_key(kind, key)))


async def peek(kind: str, key: str) -> dict[str, Any] | None:
    """Return the value without consuming it (None if absent)."""
    if not key or len(key) > 200:
        return None
    return _decode(await _store().get(_key(kind, key)))


async def claim(kind: str, key: str, ttl_s: int) -> bool:
    """Mark `key` as used for `ttl_s` seconds. True the first time, False while it is still marked (for
    one-time values that can't be stored beforehand, such as an authenticator-app code)."""
    return bool(await _store().set(_key(kind, key), "1", ex=ttl_s, nx=True))
