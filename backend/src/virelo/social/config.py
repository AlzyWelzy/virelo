# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installation-wide social settings, kept in system_settings (admin console → Social platforms).

- `social:platform:<key>`: {enabled, client_id, api_version} plus the encrypted {client_secret}. Platforms that
  need a developer app are off until an administrator enters its credentials and enables them; Mastodon and
  Bluesky need none and are on unless switched off.
- `social:network`: {private_hosts: [...]}, the explicit allow-list of local servers (see social/http.py).
- `social:mastodon-app:<sha>`: the OAuth client Virelo registered on a Mastodon server (secret encrypted).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from virelo.config import get_settings
from virelo.services.settings_store import get_setting, put_setting
from virelo.social.platforms import PLATFORMS, app_key
from virelo.social.platforms.base import AppConfig

PLATFORM_PREFIX = "social:platform:"
NETWORK_KEY = "social:network"
MASTODON_APP_PREFIX = "social:mastodon-app:"
CALLBACK_PATH = "/api/social/oauth/callback"


def redirect_uri() -> str:
    return get_settings().public_url.rstrip("/") + CALLBACK_PATH


@dataclass
class PlatformState:
    key: str
    enabled: bool
    configured: bool
    client_id: str
    client_secret_set: bool
    extra: dict[str, Any]

    @property
    def usable(self) -> bool:
        p = PLATFORMS[self.key]
        return self.enabled and (not p.needs_admin_app or self.configured)


async def platform_state(s: AsyncSession, key: str) -> PlatformState:
    p = PLATFORMS[key]
    akey = app_key(key)
    value, secret = await get_setting(s, PLATFORM_PREFIX + akey)
    own, _ = (value, secret) if akey == key else await get_setting(s, PLATFORM_PREFIX + key)
    enabled_default = not p.needs_admin_app
    enabled = bool(own.get("enabled", enabled_default))
    client_id = str(value.get("client_id") or "")
    configured = bool(client_id and secret.get("client_secret"))
    extra = {k: v for k, v in value.items() if k in ("api_version",) and v}
    return PlatformState(key, enabled, configured, client_id, bool(secret.get("client_secret")), extra)


async def app_config(s: AsyncSession, key: str) -> AppConfig | None:
    """The administrator's app credentials for a platform (None when not configured)."""
    akey = app_key(key)
    value, secret = await get_setting(s, PLATFORM_PREFIX + akey)
    if not value.get("client_id") or not secret.get("client_secret"):
        return None
    extra = {"_api_version": value["api_version"]} if value.get("api_version") else {}
    return AppConfig(
        client_id=str(value["client_id"]), client_secret=str(secret["client_secret"]), extra=extra
    )


async def put_platform(
    s: AsyncSession,
    key: str,
    *,
    enabled: bool | None,
    client_id: str | None,
    client_secret: str | None,
    api_version: str | None,
    actor: uuid.UUID,
) -> None:
    value, secret = await get_setting(s, PLATFORM_PREFIX + key)
    if enabled is not None:
        value["enabled"] = enabled
    if client_id is not None:
        value["client_id"] = client_id.strip()
    if api_version is not None:
        value["api_version"] = api_version.strip()
    new_secret = None
    if client_secret:
        new_secret = {**secret, "client_secret": client_secret.strip()}
    await put_setting(s, PLATFORM_PREFIX + key, value, new_secret, actor=actor)


async def private_hosts(s: AsyncSession) -> frozenset[str]:
    value, _ = await get_setting(s, NETWORK_KEY)
    return frozenset(str(h).lower() for h in value.get("private_hosts") or [])


async def put_private_hosts(s: AsyncSession, hosts: list[str], actor: uuid.UUID) -> None:
    await put_setting(s, NETWORK_KEY, {"private_hosts": hosts}, None, actor=actor)


def _mastodon_key(instance: str, redirect: str) -> str:
    return MASTODON_APP_PREFIX + hashlib.sha256(f"{instance}\n{redirect}".encode()).hexdigest()[:32]


async def mastodon_app(s: AsyncSession, instance: str, redirect: str) -> AppConfig | None:
    value, secret = await get_setting(s, _mastodon_key(instance, redirect))
    if value.get("client_id") and secret.get("client_secret"):
        return AppConfig(client_id=str(value["client_id"]), client_secret=str(secret["client_secret"]))
    return None


async def save_mastodon_app(s: AsyncSession, instance: str, redirect: str, app: AppConfig) -> None:
    await put_setting(
        s,
        _mastodon_key(instance, redirect),
        {"instance": instance, "client_id": app.client_id},
        {"client_secret": app.client_secret},
        actor=None,
    )


async def forget_mastodon_app(s: AsyncSession, instance: str, redirect: str) -> None:
    from virelo.db.models import SystemSetting

    row = await s.get(SystemSetting, _mastodon_key(instance, redirect))
    if row is not None:
        await s.delete(row)
