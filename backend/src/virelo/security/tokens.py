# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
import secrets


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_api_key() -> tuple[str, str, str]:
    """Returns (full_key, prefix, hash). Only the hash is stored."""
    body = secrets.token_urlsafe(32)
    key = f"vk_{body}"
    return key, key[:10], token_hash(key)
