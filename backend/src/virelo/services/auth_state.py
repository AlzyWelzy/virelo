# SPDX-License-Identifier: AGPL-3.0-or-later
"""Short-lived, single-use state for sign-in ceremonies (SSO state/nonce/PKCE, WebAuthn challenges).

Kept in Valkey with a TTL and read with GETDEL, so every value can be used at most once and expires on
its own. Values are small JSON objects; bytes (challenges) are stored base64url-encoded by the caller.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from virelo.api.deps import valkey


class _Store(Protocol):
    async def set(self, key: str, value: str, ex: int) -> Any: ...
    async def getdel(self, key: str) -> str | None: ...


def _store() -> _Store:
    return valkey()


def _key(kind: str, key: str) -> str:
    return f"authflow:{kind}:{key}"


async def put(kind: str, key: str, value: dict[str, Any], ttl_s: int) -> None:
    await _store().set(_key(kind, key), json.dumps(value), ex=ttl_s)


async def take(kind: str, key: str) -> dict[str, Any] | None:
    """Return and delete the value; None if it never existed, expired or was already used."""
    if not key or len(key) > 200:
        return None
    raw = await _store().getdel(_key(kind, key))
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
